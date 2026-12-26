import asyncio
import base64
import json
import os
from pathlib import Path
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .models import (
    AgentProfilePackage,
    AgentProfile as AgentProfileRecord,
    AvailableModel,
    Event,
    ModelProvider,
    PiRuntimeSettings,
    PiPackage,
    Project,
)
from . import standards
from .model_usage import model_pricing

MODEL_CATALOG_LIMIT = 8 * 1024 * 1024
MANAGED_PROFILE_PACKAGES = ("ponytail",)
DEFAULT_PROFILE_PACKAGES = MANAGED_PROFILE_PACKAGES
MANAGED_PROFILE_SKILLS = ("frontend-design",)
GLOBAL_PROFILE_SKILLS = ("carlo-runtime",)
COMPLETE_PROFILE = "complete"
READ_ONLY_TOOLS = ("read", "grep", "find", "ls")
IMPLEMENTATION_TOOLS = ("read", "bash", "edit", "write", "grep", "find", "ls")
REQUIRED_PROFILE_SKILLS: dict[str, tuple[str, ...]] = {
    "plan": ("carlo-planning",),
    "technical-plan": ("carlo-planning",),
    COMPLETE_PROFILE: (*GLOBAL_PROFILE_SKILLS, "carlo-planning"),
}


def available_profile_skills() -> set[str]:
    bundled = {
        path.parent.name
        for path in (Path(__file__).resolve().parents[2] / "skills").glob("*/SKILL.md")
    }
    return (bundled - set(standards.BUILTINS.values())) | set(MANAGED_PROFILE_SKILLS)


def required_profile_skills(name: str) -> tuple[str, ...]:
    return REQUIRED_PROFILE_SKILLS.get(name, ())


def available_profile_packages() -> set[str]:
    return set(MANAGED_PROFILE_PACKAGES)


def partition_plan_resources(
    names: tuple[str, ...],
    package_names: set[str],
    skill_names: set[str],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    packages = tuple(dict.fromkeys(name for name in names if name in package_names))
    skills = tuple(dict.fromkeys(name for name in names if name in skill_names))
    unknown = sorted(set(names) - package_names - skill_names)
    if unknown:
        raise ModelProviderError(f"plan has unknown resources: {', '.join(unknown)}")
    return packages, skills


@dataclass(frozen=True, slots=True)
class EncryptedCredential:
    ciphertext: bytes
    nonce: bytes


@dataclass(frozen=True, slots=True)
class DiscoveredModel:
    external_id: str
    display_name: str | None
    context_window: int | None
    max_tokens: int | None
    input_modalities: tuple[str, ...]
    reasoning: bool
    metadata: dict[str, Any]


class ModelProviderError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ModelRefreshResult:
    provider_id: int
    seen: int
    unavailable: int


@dataclass(frozen=True, slots=True)
class CompactionTokens:
    reserve_tokens: int
    keep_recent_tokens: int


def calculate_compaction(
    context_window: int,
    max_tokens: int,
    reserve_percent: int,
    keep_recent_percent: int,
) -> CompactionTokens:
    reserve = max(max_tokens, int(context_window * reserve_percent / 100))
    keep_recent = int(context_window * keep_recent_percent / 100)
    if reserve >= context_window or keep_recent >= context_window - reserve:
        raise ModelProviderError("compaction policy does not fit the model context")
    return CompactionTokens(reserve, keep_recent)


def validate_runtime_policy(policy: dict[str, Any]) -> None:
    allowed = {
        "context_window_percent", "reserve_tokens", "keep_recent_percent",
        "enable_thinking", "context_window_tokens",
    }
    unknown = set(policy) - allowed
    if unknown:
        raise ModelProviderError(f"unknown context policy fields: {', '.join(sorted(unknown))}")
    for key in ("context_window_percent", "keep_recent_percent"):
        if key in policy and (type(policy[key]) is not int or not 1 <= policy[key] <= 100):
            raise ModelProviderError(f"{key} must be an integer between 1 and 100")
    if "reserve_tokens" in policy and (type(policy["reserve_tokens"]) is not int or policy["reserve_tokens"] < 1):
        raise ModelProviderError("reserve_tokens must be a positive integer")
    if "context_window_tokens" in policy:
        cap = policy["context_window_tokens"]
        if type(cap) is not int or cap < 16_384 or cap & (cap - 1):
            raise ModelProviderError("context_window_tokens must be a power of two of at least 16k")
    if "enable_thinking" in policy and type(policy["enable_thinking"]) is not bool:
        raise ModelProviderError("enable_thinking must be a boolean")


def resolve_runtime_policy(
    profile_name: str,
    policy: dict[str, Any],
    context_window: int,
    max_tokens: int,
    reserve_percent: int,
    keep_recent_percent: int,
    *,
    api: str = "openai-completions",
) -> tuple[int, int, CompactionTokens, dict[str, Any] | None]:
    validate_runtime_policy(policy)
    cap = policy.get("context_window_tokens", context_window)
    context_window = min(context_window, cap)
    if context_window <= max_tokens:
        raise ModelProviderError("context_window_tokens must exceed max_tokens")
    percent = policy.get("context_window_percent", 100)
    recent_percent = policy.get("keep_recent_percent", keep_recent_percent)
    exposed_window = max(max_tokens + 1, int(context_window * percent / 100))
    default_reserve = max(max_tokens, int(exposed_window * reserve_percent / 100))
    reserve = policy.get("reserve_tokens", default_reserve)
    if type(reserve) is not int or reserve < max_tokens or reserve >= exposed_window:
        raise ModelProviderError("reserve_tokens must be at least max_tokens and below the exposed context window")
    recent = int(exposed_window * recent_percent / 100)
    if recent >= exposed_window - reserve:
        raise ModelProviderError("keep_recent_percent does not fit the exposed context window")
    thinking = policy.get("enable_thinking", False if profile_name == "implementation" else None)
    sampling = (
        {"chat_template_kwargs": {"enable_thinking": thinking}}
        if thinking is not None and api == "openai-completions" else None
    )
    return context_window, percent, CompactionTokens(reserve, recent), sampling


def context_pack_budget(context_window: int, max_tokens: int, percent: int, compaction: CompactionTokens) -> int:
    """Leave the configured recent-context allowance free for Pi and tool results."""
    exposed = max(max_tokens + 1, int(context_window * percent / 100))
    return exposed - compaction.reserve_tokens - compaction.keep_recent_tokens


async def resolve_agent_profile(
    session: AsyncSession,
    record: AgentProfileRecord,
    cipher: "CredentialCipher | None",
    *,
    extra_skills: tuple[str, ...] = (),
    default_tools: tuple[str, ...] = READ_ONLY_TOOLS,
    workflow_skill: str | None = None,
    project: Project | None = None,
) -> Any:
    from .provider import AgentProfile, ResolvedModel, ResolvedPiPackage

    tools = tuple(record.permissions.get("tools", default_tools))
    runtime = await session.get(PiRuntimeSettings, 1)
    selections = standards.effective(runtime, project)
    try:
        instructions = await standards.instructions(session, selections)
    except ValueError as error:
        raise ModelProviderError(str(error)) from error
    records = list(
        await session.scalars(
            select(PiPackage)
            .outerjoin(
                AgentProfilePackage,
                AgentProfilePackage.package_id == PiPackage.id,
            )
            .where(
                PiPackage.enabled.is_(True),
                (PiPackage.is_default.is_(True))
                | (AgentProfilePackage.agent_profile_id == record.id)
                | (PiPackage.identity.in_(extra_skills)),
            )
            .distinct()
            .order_by(PiPackage.identity)
        )
    )
    dynamic_package_names = {package.identity for package in records}
    supplied_skills = {
        skill
        for package in records
        for skill in package.resources.get("skills", [])
        if isinstance(skill, str)
    }
    plan_packages, plan_skills = partition_plan_resources(
        extra_skills,
        dynamic_package_names or available_profile_packages(),
        available_profile_skills() | supplied_skills,
    )
    plan_skills = tuple(skill for skill in plan_skills if skill not in supplied_skills)
    legacy_packages = () if records else tuple(
        dict.fromkeys(
            (
                *(runtime.default_packages if runtime else DEFAULT_PROFILE_PACKAGES),
                *record.default_packages,
                *plan_packages,
            )
        )
    )
    unknown_packages = sorted(set(legacy_packages) - available_profile_packages())
    if unknown_packages:
        raise ModelProviderError(
            f"agent profile has unknown packages: {', '.join(unknown_packages)}"
        )
    configured_skills = (
        *(runtime.default_skills if runtime else ()),
        *record.default_skills,
        *plan_skills,
    )
    if workflow_skill:
        configured_skills = tuple(
            skill
            for skill in configured_skills
            if skill not in {"carlo-planning", "carlo-discovery"}
        )
    skills = tuple(
        dict.fromkeys(
            (
                *GLOBAL_PROFILE_SKILLS,
                *(
                    (workflow_skill,)
                    if workflow_skill
                    else required_profile_skills(record.name)
                ),
                *configured_skills,
            )
        )
    )
    unknown_skills = sorted(set(skills) - available_profile_skills())
    if unknown_skills:
        raise ModelProviderError(f"agent profile has unknown skills: {', '.join(unknown_skills)}")
    model_id = record.available_model_id
    if model_id is None:
        raise ModelProviderError("agent profile has no managed model")
    provider: ModelProvider | None = None
    model: AvailableModel | None = None
    model = await session.get(AvailableModel, model_id)
    if model is None:
        raise ModelProviderError("selected model was not found")
    provider = await session.get(ModelProvider, model.model_provider_id)

    if provider is None or model is None:
        raise ModelProviderError("selected model configuration is incomplete")
    if not provider.active:
        raise ModelProviderError("selected model provider is inactive")
    if model.status != "AVAILABLE":
        raise ModelProviderError("selected model is unavailable")
    context_window = model.effective_context_window
    max_tokens = model.effective_max_tokens
    if context_window is None or max_tokens is None:
        raise ModelProviderError("selected model has no verified context limits")
    reserve_percent = runtime.reserve_percent if runtime else 10
    keep_recent_percent = runtime.keep_recent_percent if runtime else 20
    subscription = provider.kind == "pi-subscription"
    credential_path = None
    auth_connection = None
    if subscription:
        from .subscription_auth import auth_directory, SubscriptionAuthError
        try:
            credential_path = str(auth_directory(provider) / "auth.json")
        except SubscriptionAuthError as error:
            raise ModelProviderError(str(error)) from error
        auth_connection = provider.compatibility["carlo_subscription"]["connection_id"]
    api_key = None if subscription else _provider_api_key(provider, cipher, selected=True)
    compatibility = dict(provider.compatibility)
    compatibility.pop("carlo_subscription", None)
    default_api = (
        "openai-responses"
        if urlparse(provider.base_url).hostname == "api.openai.com"
        else "openai-completions"
    )
    api = "openai-codex-responses" if subscription else str(compatibility.pop("api", default_api))
    context_window, percent, compaction, sampling_params = resolve_runtime_policy(
        record.name, record.context_policy or {}, context_window, max_tokens,
        reserve_percent, keep_recent_percent, api=api,
    )
    packages: tuple[Any, ...] = (
        tuple(
            ResolvedPiPackage(
                package.id,
                package.identity,
                package.source,
                package.active_version or "unresolved",
                package.active_artifact_path or "",
                package.resources,
            )
            for package in records
        )
        if records
        else legacy_packages
    )
    if record.name in {"plan", "technical-plan"}:
        packages = tuple(
            package for package in packages
            if getattr(package, "identity", package) != "superpowers"
        )
    pricing, pricing_source = model_pricing(provider.base_url, model.external_id, provider.slug)
    if subscription:
        pricing, pricing_source = None, "subscription"
    return AgentProfile(
        profile_id=record.id,
        standards=selections,
        standard_instructions=instructions,
        name=record.name,
        model=None,
        effort=record.effort,
        tools=tools,
        skills=skills,
        resolved_model=ResolvedModel(
            pricing=pricing,
            pricing_source=pricing_source,
            model_provider_id=provider.id,
            available_model_id=model.id,
            provider_slug=provider.slug,
            base_url=provider.base_url,
            api=api,
            external_id=model.external_id,
            display_name=model.display_name or model.external_id,
            api_key=api_key,
            billing_mode="subscription" if subscription else "api",
            auth_connection=auth_connection,
            credential_path=credential_path,
            compatibility=compatibility,
            input_modalities=tuple(model.input_modalities or ["text"]),
            reasoning=model.reasoning or bool(record.effort and record.effort != "off"),
            context_window=context_window,
            max_tokens=max_tokens,
            compaction_enabled=runtime.compaction_enabled if runtime else True,
            reserve_tokens=compaction.reserve_tokens,
            keep_recent_tokens=compaction.keep_recent_tokens,
            context_window_percent=percent,
            sampling_params=sampling_params,
        ),
        packages=packages,
        permissions=dict(record.permissions),
        context_policy=dict(record.context_policy or {}),
        execution_policy=dict(record.execution_policy or {}),
    )


def model_runtime_evidence(profile: Any) -> dict[str, Any] | None:
    model = profile.resolved_model
    if model is None:
        return None
    return {
        "profile": profile.name,
        "profile_id": profile.profile_id,
        "model_provider_id": model.model_provider_id,
        "available_model_id": model.available_model_id,
        "model_provider": model.provider_slug,
        "model": model.external_id,
        "context_window": model.context_window,
        "max_tokens": model.max_tokens,
        "reserve_tokens": model.reserve_tokens,
        "keep_recent_tokens": model.keep_recent_tokens,
    }


async def implementation_planning_target(
    session: AsyncSession,
) -> dict[str, Any]:
    record = await session.scalar(select(AgentProfileRecord).where(AgentProfileRecord.name == "implementation"))
    model_id = record.available_model_id if record else None
    model = await session.get(AvailableModel, model_id) if model_id else None
    if record is None or model is None or model.effective_context_window is None:
        return {}
    runtime = await session.get(PiRuntimeSettings, 1)
    window, percent, compaction, _ = resolve_runtime_policy(
        "implementation", record.context_policy or {}, model.effective_context_window,
        model.effective_max_tokens, runtime.reserve_percent if runtime else 10,
        runtime.keep_recent_percent if runtime else 20,
    )
    return {
        "model": model.external_id,
        "usable_input_tokens": int(window * percent / 100) - compaction.reserve_tokens,
        "context_pack_budget_tokens": context_pack_budget(
            window, model.effective_max_tokens, percent, compaction,
        ),
    }


class CredentialCipher:
    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("credential encryption key must contain 32 bytes")
        self._cipher = AESGCM(key)

    @classmethod
    def from_base64(cls, value: str) -> "CredentialCipher":
        return cls(base64.b64decode(value, validate=True))

    def encrypt(self, secret: str) -> EncryptedCredential:
        nonce = os.urandom(12)
        return EncryptedCredential(
            self._cipher.encrypt(
                nonce, secret.encode(), b"carlo:model-provider:v1"
            ),
            nonce,
        )

    def decrypt(self, ciphertext: bytes, nonce: bytes) -> str:
        return self._cipher.decrypt(
            nonce, ciphertext, b"carlo:model-provider:v1"
        ).decode()


def parse_openai_models(payload: Any) -> list[DiscoveredModel]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ModelProviderError("model provider returned an invalid catalog")
    if len(payload["data"]) > 10_000:
        raise ModelProviderError("model provider returned too many models")
    result: list[DiscoveredModel] = []
    seen: set[str] = set()
    for value in payload["data"]:
        if not isinstance(value, dict):
            continue
        external_id = value.get("id")
        if (
            not isinstance(external_id, str)
            or not external_id
            or len(external_id) > 240
            or external_id in seen
        ):
            continue
        seen.add(external_id)
        display_name = value.get("name")
        if not isinstance(display_name, str) or len(display_name) > 240:
            display_name = None
        modalities = value.get("input") or value.get("input_modalities") or []
        reasoning = value.get("reasoning")
        result.append(
            DiscoveredModel(
                external_id=external_id,
                display_name=display_name,
                context_window=_first_positive_integer(
                    value, "context_window", "context_length", "max_model_len"
                ),
                max_tokens=_first_positive_integer(value, "max_tokens"),
                input_modalities=tuple(
                    item for item in modalities if isinstance(item, str)
                )
                if isinstance(modalities, list)
                else (),
                reasoning=reasoning is True or (
                    isinstance(reasoning, dict) and bool(reasoning.get("supported_efforts"))
                ),
                metadata=value,
            )
        )
    return result


async def fetch_openai_models(
    provider: ModelProvider, api_key: str | None
) -> list[DiscoveredModel]:
    if provider.kind == "pi-subscription":
        from .subscription_auth import subscription_catalog
        return parse_openai_models(await subscription_catalog(provider))
    return parse_openai_models(
        await asyncio.to_thread(_fetch_json, provider.base_url, api_key)
    )


async def refresh_model_provider(
    factory: async_sessionmaker[AsyncSession],
    cipher: CredentialCipher | None,
    provider_id: int,
    *,
    fetcher: Callable[
        [ModelProvider, str | None], Awaitable[list[DiscoveredModel]]
    ] = fetch_openai_models,
    now: datetime | None = None,
) -> ModelRefreshResult:
    now = now or datetime.now(UTC)
    try:
        async with factory() as session:
            provider = await session.get(ModelProvider, provider_id)
            if provider is None:
                raise ModelProviderError("model provider not found")
            if not provider.active:
                raise ModelProviderError("model provider is inactive")
            api_key = _provider_api_key(provider, cipher)
            provider.last_refresh_attempt_at = now
            await session.commit()
    except ModelProviderError as error:
        await _record_refresh_failure(factory, provider_id, now, error)
        raise

    try:
        discovered = await fetcher(provider, api_key)
    except Exception as error:
        await _record_refresh_failure(factory, provider_id, now, error)
        raise ModelProviderError(str(error)) from error

    async with factory() as session:
        provider = await session.get(ModelProvider, provider_id)
        if provider is None:
            raise ModelProviderError("model provider was deleted during refresh")
        existing = {
            model.external_id: model
            for model in (
                await session.scalars(
                    select(AvailableModel).where(
                        AvailableModel.model_provider_id == provider_id
                    )
                )
            ).all()
        }
        seen: set[str] = set()
        became_available: list[str] = []
        for entry in discovered:
            seen.add(entry.external_id)
            model = existing.get(entry.external_id)
            if model is None:
                model = AvailableModel(
                    model_provider_id=provider_id, external_id=entry.external_id
                )
                session.add(model)
                existing[entry.external_id] = model
                became_available.append(entry.external_id)
            elif model.status != "AVAILABLE":
                became_available.append(entry.external_id)
            model.display_name = entry.display_name
            model.status = "AVAILABLE"
            model.discovered_context_window = entry.context_window
            model.discovered_max_tokens = entry.max_tokens
            model.input_modalities = list(entry.input_modalities)
            model.reasoning = entry.reasoning
            model.metadata_json = entry.metadata
            model.last_seen_at = now
        unavailable = 0
        became_unavailable: list[str] = []
        for external_id, model in existing.items():
            if external_id not in seen:
                if model.status == "AVAILABLE":
                    became_unavailable.append(external_id)
                model.status = "UNAVAILABLE"
                unavailable += 1
        await session.flush()
        provider.last_refresh_success_at = now
        provider.last_refresh_status = "SUCCESS"
        provider.last_refresh_error = None
        if became_available or became_unavailable:
            session.add(
                Event(
                    type="model_provider.availability_changed",
                    payload={
                        "model_provider_id": provider_id,
                        "available": became_available,
                        "unavailable": became_unavailable,
                    },
                )
            )
        session.add(
            Event(
                type="model_provider.refresh_completed",
                payload={
                    "model_provider_id": provider_id,
                    "seen": len(discovered),
                    "unavailable": unavailable,
                },
            )
        )
        await session.commit()
        return ModelRefreshResult(provider_id, len(discovered), unavailable)


async def refresh_due_model_providers(
    factory: async_sessionmaker[AsyncSession],
    cipher: CredentialCipher | None,
    *,
    now: datetime | None = None,
    fetcher: Callable[
        [ModelProvider, str | None], Awaitable[list[DiscoveredModel]]
    ] = fetch_openai_models,
) -> int:
    now = now or datetime.now(UTC)
    async with factory() as session:
        providers = (
            await session.scalars(
                select(ModelProvider)
                .where(ModelProvider.active.is_(True))
                .order_by(ModelProvider.id)
            )
        ).all()
    due = [
        provider.id
        for provider in providers
        if provider.last_refresh_attempt_at is None
        or provider.last_refresh_attempt_at
        <= now - timedelta(minutes=provider.refresh_interval_minutes)
    ]
    for provider_id in due:
        try:
            await refresh_model_provider(
                factory, cipher, provider_id, fetcher=fetcher, now=now
            )
        except ModelProviderError:
            pass
    return len(due)


async def _record_refresh_failure(
    factory: async_sessionmaker[AsyncSession],
    provider_id: int,
    now: datetime,
    error: Exception,
) -> None:
    message = str(error).strip()[:500] or error.__class__.__name__
    async with factory() as session:
        provider = await session.get(ModelProvider, provider_id)
        if provider is None:
            return
        provider.last_refresh_attempt_at = now
        provider.last_refresh_status = "FAILED"
        provider.last_refresh_error = message
        session.add(
            Event(
                type="model_provider.refresh_failed",
                payload={"model_provider_id": provider_id, "error": message},
            )
        )
        await session.commit()


def _fetch_json(base_url: str, api_key: str | None) -> Any:
    url = f"{base_url.rstrip('/')}/models"
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ModelProviderError("model provider URL must be HTTP(S)")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=15) as response:
            body = response.read(MODEL_CATALOG_LIMIT + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as error:
        raise ModelProviderError(f"model catalog request failed: {error}") from error
    if len(body) > MODEL_CATALOG_LIMIT:
        raise ModelProviderError("model provider catalog exceeds 8 MiB")
    try:
        return json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ModelProviderError("model provider returned invalid JSON") from error


def _first_positive_integer(value: dict[str, Any], *keys: str) -> int | None:
    for key in keys:
        candidate = value.get(key)
        if isinstance(candidate, int) and not isinstance(candidate, bool) and candidate > 0:
            return candidate
    return None


def _provider_api_key(
    provider: ModelProvider,
    cipher: CredentialCipher | None,
    *,
    selected: bool = False,
) -> str | None:
    prefix = "selected model provider" if selected else "model provider"
    ciphertext = provider.credential_ciphertext
    nonce = provider.credential_nonce
    if ciphertext is None and nonce is None:
        return None
    if ciphertext is None or nonce is None:
        raise ModelProviderError(f"{prefix} credential configuration is incomplete")
    if cipher is None:
        raise ModelProviderError("credential encryption is not configured")
    try:
        return cipher.decrypt(ciphertext, nonce)
    except (InvalidTag, UnicodeDecodeError) as error:
        raise ModelProviderError(f"{prefix} credential could not be decrypted") from error
