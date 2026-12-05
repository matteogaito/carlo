"""Remote device login through Pi. OAuth secrets stay in Pi's private server store."""

import asyncio
import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select

from .models import AvailableModel, Event, ModelProvider, Project

KIND = "pi-subscription"
SLUG = "openai-codex"
BASE_URL = "https://chatgpt.com/backend-api"
HELPER = Path(__file__).resolve().parents[2] / "scripts/pi-subscription-auth.mjs"


class SubscriptionAuthError(Exception):
    def __init__(self, code: str, **params):
        super().__init__(code)
        self.params = params

    def detail(self):
        return {"code": str(self), "params": self.params}


def pi_package_root(executable: str) -> Path:
    binary = shutil.which(executable)
    if binary:
        for parent in Path(binary).resolve().parents:
            metadata = parent / "package.json"
            if metadata.is_file():
                try:
                    name = json.loads(metadata.read_text()).get("name", "")
                except (OSError, ValueError):
                    continue
                if isinstance(name, str) and name.endswith("/pi-coding-agent"):
                    return parent
    if not binary:
        raise SubscriptionAuthError("subscription.pi_not_found", executable=executable)
    raise SubscriptionAuthError("subscription.pi_sdk_not_found", executable=binary)


def auth_directory(provider: ModelProvider) -> Path:
    value = provider.compatibility.get("carlo_subscription", {})
    path = Path(value.get("directory", ""))
    credential = path / "auth.json"
    if not path.is_absolute() or path.is_symlink() or credential.is_symlink() or not credential.is_file():
        raise SubscriptionAuthError("subscription.authorization_missing")
    return path


async def start_helper(executable: str, action: str, directory: Path):
    node = shutil.which("node")
    if not node:
        raise SubscriptionAuthError("subscription.node_not_found")
    environment = {
        key: value for key, value in os.environ.items()
        if key in {"PATH", "HOME", "TMPDIR", "SYSTEMROOT", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS"}
    }
    environment.update(PI_CODING_AGENT_DIR=str(directory), PI_OFFLINE="1")
    return await asyncio.create_subprocess_exec(
        node, str(HELPER), str(pi_package_root(executable)), action, str(directory),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=environment, limit=1_048_576,
    )


async def stop_helper(process):
    if process.returncode is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            process.kill()
            await process.wait()


async def helper_result(executable: str, action: str, directory: Path) -> dict:
    from .maintenance import pi_process_lock

    async with pi_process_lock(directory.parent.parent / "pi-runtime.lock", exclusive=False):
        return await _helper_result(executable, action, directory)


async def _helper_result(executable: str, action: str, directory: Path) -> dict:
    process = await start_helper(executable, action, directory)
    try:
        async with asyncio.timeout(45):
            while line := await process.stdout.readline():
                event = json.loads(line)
                if event.get("type") == ("disconnected" if action == "logout" else "connected"):
                    if await process.wait() != 0:
                        break
                    return event
                if event.get("type") == "error":
                    break
        raise SubscriptionAuthError("subscription.authorization_unavailable")
    except (TimeoutError, ValueError, OSError) as error:
        raise SubscriptionAuthError("subscription.authorization_check_failed") from error
    finally:
        await stop_helper(process)


async def subscription_catalog(provider: ModelProvider) -> dict:
    return await helper_result(os.getenv("CARLO_PI_EXECUTABLE", "pi"), "catalog", auth_directory(provider))


@dataclass
class PendingLogin:
    id: str
    owner: int
    directory: Path
    status: str = "starting"
    user_code: str | None = None
    verification_uri: str | None = None
    expires_in: int = 900
    message: str | None = None
    task: asyncio.Task | None = field(default=None, repr=False)

    def view(self):
        return {key: getattr(self, key) for key in (
            "id", "status", "user_code", "verification_uri", "expires_in", "message",
        )}


class SubscriptionAuth:
    def __init__(self, factory, settings):
        self.factory = factory
        self.settings = settings
        self.root = Path(settings.artifact_root).resolve() / "pi-subscriptions"
        self.pending: PendingLogin | None = None
        self.lock = asyncio.Lock()

    async def start(self, owner: int) -> dict:
        async with self.lock:
            if self.pending and self.pending.task and not self.pending.task.done():
                if self.pending.owner != owner:
                    raise SubscriptionAuthError("subscription.login_in_progress")
                return self.pending.view()
            pi_package_root(self.settings.pi_executable)
            async with self.factory() as session:
                repositories = (await session.scalars(select(Project.repository_path))).all()
            if any(self.root.is_relative_to(Path(repository).resolve()) for repository in repositories):
                raise SubscriptionAuthError("subscription.store_inside_repository")
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.root.chmod(0o700)
            pending = PendingLogin(uuid4().hex, owner, self.root / uuid4().hex)
            pending.directory.mkdir(mode=0o700)
            self.pending = pending
            pending.task = asyncio.create_task(self._login(pending))
            return pending.view()

    def get(self, login_id: str, owner: int) -> PendingLogin:
        if not self.pending or self.pending.id != login_id or self.pending.owner != owner:
            raise SubscriptionAuthError("subscription.login_not_found")
        return self.pending

    async def cancel(self, login_id: str, owner: int):
        pending = self.get(login_id, owner)
        if pending.task and not pending.task.done():
            pending.task.cancel()
            await asyncio.gather(pending.task, return_exceptions=True)
            if pending.status in {"starting", "waiting"}:
                pending.status = "cancelled"
                await asyncio.to_thread(shutil.rmtree, pending.directory, True)

    async def close(self):
        if self.pending:
            await self.cancel(self.pending.id, self.pending.owner)

    async def disconnect(self):
        async with self.lock:
            await self.close()
            async with self.factory() as session:
                provider = await session.scalar(select(ModelProvider).where(
                    ModelProvider.slug == SLUG, ModelProvider.kind == KIND,
                ).with_for_update())
                if provider is None:
                    return
                provider.active = False
                session.add(Event(type="model_provider.updated", payload={
                    "model_provider_id": provider.id, "fields": ["active"],
                }))
                await session.commit()
            # Include old stores retained for immutable running-session snapshots.
            if self.root.is_dir():
                for directory in self.root.iterdir():
                    if directory.is_dir() and not directory.is_symlink() and (directory / "auth.json").is_file():
                        try:
                            await helper_result(self.settings.pi_executable, "logout", directory)
                        except SubscriptionAuthError as error:
                            raise SubscriptionAuthError("subscription.disconnect_not_confirmed") from error

    async def _login(self, pending: PendingLogin):
        from .maintenance import pi_process_lock

        async with pi_process_lock(self.root.parent / "pi-runtime.lock", exclusive=False):
            await self._run_login(pending)

    async def _run_login(self, pending: PendingLogin):
        process = None
        try:
            process = await start_helper(self.settings.pi_executable, "login", pending.directory)
            async with asyncio.timeout(15 * 60):
                while line := await process.stdout.readline():
                    event = json.loads(line)
                    if event.get("type") == "device_code":
                        if event.get("verification_uri") != "https://auth.openai.com/codex/device":
                            raise SubscriptionAuthError("subscription.unexpected_authorization_url")
                        code = event.get("user_code")
                        if not isinstance(code, str) or not code or len(code) > 64:
                            raise SubscriptionAuthError("subscription.invalid_device_code")
                        pending.user_code = code
                        pending.verification_uri = event["verification_uri"]
                        pending.status = "waiting"
                    elif event.get("type") == "connected":
                        if await process.wait() != 0:
                            break
                        await self._save(pending, event)
                        pending.status = "connected"
                        return
                    elif event.get("type") == "error":
                        break
            pending.status = "failed"
            pending.message = "subscription.login_incomplete"
        except TimeoutError:
            pending.status = "failed"
            pending.message = "subscription.code_expired"
        except asyncio.CancelledError:
            pending.status = "cancelled"
            raise
        except Exception:
            pending.status = "failed"
            pending.message = "subscription.connection_failed"
        finally:
            if process:
                await stop_helper(process)
            pending.user_code = pending.verification_uri = None
            if pending.status != "connected":
                # This directory belongs only to the unsuccessful login, never to an active profile.
                await asyncio.to_thread(shutil.rmtree, pending.directory, True)

    async def _save(self, pending: PendingLogin, catalog: dict):
        from .model_providers import parse_openai_models

        models = parse_openai_models(catalog)
        if not models or not (pending.directory / "auth.json").is_file():
            raise SubscriptionAuthError("subscription.invalid_catalog")
        (pending.directory / "auth.json").chmod(0o600)
        async with self.factory() as session:
            provider = await session.scalar(select(ModelProvider).where(ModelProvider.slug == SLUG).with_for_update())
            if provider is not None and provider.kind != KIND:
                raise SubscriptionAuthError("subscription.provider_name_conflict")
            if provider is None:
                provider = ModelProvider(name="ChatGPT subscription", slug=SLUG, kind=KIND, base_url=BASE_URL)
                session.add(provider)
                await session.flush()
            # A new authorization has a distinct store; running sessions keep their original account.
            provider.compatibility = {"carlo_subscription": {
                "connection_id": pending.directory.name, "directory": str(pending.directory),
            }}
            provider.active = True
            provider.credential_hint = "ChatGPT subscription"
            provider.last_refresh_status = "SUCCESS"
            provider.last_refresh_error = None
            provider.last_refresh_attempt_at = provider.last_refresh_success_at = datetime.now(UTC)
            existing = {model.external_id: model for model in (await session.scalars(
                select(AvailableModel).where(AvailableModel.model_provider_id == provider.id)
            )).all()}
            for entry in models:
                model = existing.pop(entry.external_id, None)
                if model is None:
                    model = AvailableModel(model_provider_id=provider.id, external_id=entry.external_id)
                    session.add(model)
                model.display_name = entry.display_name
                model.status = "AVAILABLE"
                model.discovered_context_window = entry.context_window
                model.discovered_max_tokens = entry.max_tokens
                model.input_modalities = list(entry.input_modalities)
                model.reasoning = entry.reasoning
                model.metadata_json = entry.metadata
            for model in existing.values():
                model.status = "UNAVAILABLE"
            session.add(Event(type="model_provider.updated", payload={
                "model_provider_id": provider.id, "fields": ["subscription_connection"],
            }))
            await session.commit()
