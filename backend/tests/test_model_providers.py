import importlib
import importlib.util
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from carlo import models


def test_credential_cipher_round_trip_uses_random_nonces() -> None:
    assert importlib.util.find_spec("carlo.model_providers") is not None, (
        "model provider security is missing"
    )
    module = importlib.import_module("carlo.model_providers")
    cipher = module.CredentialCipher(b"x" * 32)

    first = cipher.encrypt("sk-secret")
    second = cipher.encrypt("sk-secret")

    assert first != second
    assert cipher.decrypt(first.ciphertext, first.nonce) == "sk-secret"
    assert b"sk-secret" not in first.ciphertext


def test_model_provider_records_keep_discovered_and_overridden_limits() -> None:
    assert hasattr(models, "ModelProvider"), "model provider persistence is missing"
    assert hasattr(models, "AvailableModel"), "model catalog persistence is missing"
    provider = models.ModelProvider(
        name="Local OMLX",
        slug="omlx",
        kind="openai-compatible",
        base_url="http://127.0.0.1:11435/v1",
    )
    model = models.AvailableModel(
        model_provider=provider,
        external_id="qwen",
        discovered_context_window=65_536,
        discovered_max_tokens=16_384,
        context_window_override=131_072,
    )

    assert model.effective_context_window == 131_072
    assert model.effective_max_tokens == 16_384
    assert provider.models == [model]


def test_missing_output_limit_is_capped_to_the_discovered_context() -> None:
    model = models.AvailableModel(
        external_id="small-model",
        discovered_context_window=8_192,
    )

    assert model.effective_max_tokens == 2_048


def test_missing_context_limit_requires_an_override() -> None:
    model = models.AvailableModel(
        external_id="large-output-model",
        discovered_max_tokens=32_768,
    )

    assert model.effective_context_window is None


def test_implementation_profile_uses_model_window_and_proportional_compaction() -> None:
    from carlo.model_providers import resolve_runtime_policy

    window, percent, compaction, sampling = resolve_runtime_policy(
        "implementation", {}, 131_072, 8_192, 10, 20
    )

    assert window == 131_072
    assert percent == 100
    assert compaction.reserve_tokens == 13_107
    assert compaction.keep_recent_tokens == 26_214
    assert sampling == {"chat_template_kwargs": {"enable_thinking": False}}


def test_thinking_template_parameter_is_not_sent_to_responses_api() -> None:
    from carlo.model_providers import resolve_runtime_policy

    _, _, _, sampling = resolve_runtime_policy(
        "implementation", {}, 131_072, 8_192, 10, 20, api="openai-responses"
    )

    assert sampling is None


def test_implementation_profile_uses_advertised_262k_model_window() -> None:
    from carlo.model_providers import resolve_runtime_policy

    window, percent, compaction, _ = resolve_runtime_policy(
        "implementation", {}, 262_144, 8_192, 10, 20
    )

    assert window == 262_144
    assert percent == 100
    assert compaction.keep_recent_tokens == 52_428


def test_profile_can_override_window_reserve_and_thinking() -> None:
    from carlo.model_providers import resolve_runtime_policy

    window, percent, compaction, sampling = resolve_runtime_policy(
        "implementation",
        {"context_window_tokens": 131_072, "context_window_percent": 90, "reserve_tokens": 12_000,
         "keep_recent_percent": 15, "enable_thinking": True},
        131_072, 8_192, 10, 20,
    )

    assert window == 131_072
    assert percent == 90
    assert compaction.reserve_tokens == 12_000
    assert compaction.keep_recent_tokens == int(int(131_072 * .9) * .15)
    assert sampling == {"chat_template_kwargs": {"enable_thinking": True}}


@pytest.mark.parametrize("policy", [
    {"context_window_percent": 0},
    {"context_window_percent": 101},
    {"reserve_tokens": 131_072},
    {"enable_thinking": "false"},
    {"context_window_tokens": 0},
    {"context_window_tokens": None},
    {"context_window_tokens": 48_000},
    {"unexpected": 1},
])
def test_profile_runtime_policy_rejects_invalid_values(policy) -> None:
    from carlo.model_providers import ModelProviderError, resolve_runtime_policy

    with pytest.raises(ModelProviderError):
        resolve_runtime_policy("implementation", policy, 131_072, 8_192, 10, 20)


def test_openai_catalog_parser_reads_all_models_and_common_context_fields() -> None:
    module = importlib.import_module("carlo.model_providers")
    assert hasattr(module, "parse_openai_models"), "catalog discovery is missing"

    entries = module.parse_openai_models(
        {
            "object": "list",
            "data": [
                {"id": "qwen", "max_model_len": 65_536},
                {"id": "router-model", "context_length": 131_072, "max_tokens": 8_192},
                {"id": "reasoning-model", "reasoning": {"supported_efforts": ["low", "high"]}},
                {"id": "unknown-limits"},
            ],
        }
    )

    assert [entry.external_id for entry in entries] == [
        "qwen",
        "router-model",
        "reasoning-model",
        "unknown-limits",
    ]
    assert entries[0].context_window == 65_536
    assert entries[1].context_window == 131_072
    assert entries[1].max_tokens == 8_192
    assert entries[2].reasoning is True
    assert entries[3].context_window is None


@pytest.mark.asyncio
@pytest.mark.parametrize("slug,base_url", [
    ("omlx", "http://127.0.0.1:11435/v1"),
    ("omlx", "https://remote.example/v1"),
    ("other", "http://127.0.0.1:11435/v1"),
])
async def test_profile_effort_and_policies_are_independent_of_provider_identity(model_factory, slug, base_url) -> None:
    from carlo.model_providers import resolve_agent_profile

    async with model_factory() as session:
        openai = models.ModelProvider(
            name="OpenAI", slug="gpt", kind="openai-compatible",
            base_url="https://api.openai.com/v1",
        )
        local = models.ModelProvider(
            name="Compatible provider", slug=slug, kind="openai-compatible",
            base_url=base_url,
        )
        remote_model = models.AvailableModel(
            model_provider=openai, external_id="gpt-6-sol", status="AVAILABLE",
            discovered_context_window=65_536, discovered_max_tokens=16_384,
            reasoning=False, metadata_json={"id": "gpt-6-sol"},
        )
        local_model = models.AvailableModel(
            model_provider=local, external_id="qwen", status="AVAILABLE",
            discovered_context_window=65_536, discovered_max_tokens=8_192,
            reasoning=True,
        )
        session.add_all([openai, local, remote_model, local_model])
        await session.flush()
        remote_profile = models.AgentProfile(
            name="plan", provider="pi", effort="high", available_model_id=remote_model.id,
            permissions={}, default_skills=[], default_packages=[], context_policy={},
        )
        local_profile = models.AgentProfile(
            name="implementation", provider="pi", effort="high", available_model_id=local_model.id,
            permissions={"tools": ["read", "edit"]}, default_skills=["carlo-ui-design"], default_packages=[],
            context_policy={"enable_thinking": True},
            execution_policy={"max_tool_calls": 12},
        )
        session.add_all([remote_profile, local_profile])
        await session.flush()

        remote = await resolve_agent_profile(session, remote_profile, None)
        omlx = await resolve_agent_profile(session, local_profile, None)

    assert remote.effort == "high"
    assert remote.resolved_model.reasoning is True
    assert remote.resolved_model.api == "openai-responses"
    assert omlx.effort == "high"
    assert omlx.resolved_model.reasoning is True
    assert omlx.resolved_model.api == "openai-completions"
    assert omlx.resolved_model.sampling_params == {"chat_template_kwargs": {"enable_thinking": True}}
    assert omlx.tools == ("read", "edit")
    assert "carlo-ui-design" in omlx.skills
    assert omlx.permissions == {"tools": ["read", "edit"]}
    assert omlx.context_policy == {"enable_thinking": True}
    assert omlx.execution_policy == {"max_tool_calls": 12}


@pytest.mark.asyncio
async def test_profiles_sharing_a_model_keep_distinct_execution_settings(model_factory) -> None:
    from carlo.model_providers import resolve_agent_profile

    async with model_factory() as session:
        provider = models.ModelProvider(
            name="Shared", slug="omlx", kind="openai-compatible",
            base_url="http://127.0.0.1:11435/v1",
        )
        model = models.AvailableModel(
            model_provider=provider, external_id="shared", status="AVAILABLE",
            discovered_context_window=65_536, discovered_max_tokens=8_192,
            reasoning=True,
        )
        session.add_all([provider, model])
        await session.flush()
        reader = models.AgentProfile(
            name="reader", provider="pi", effort="off", available_model_id=model.id,
            permissions={"tools": []}, default_skills=[], default_packages=[],
            context_policy={"enable_thinking": False}, execution_policy={},
        )
        writer = models.AgentProfile(
            name="writer", provider="pi", effort="high", available_model_id=model.id,
            permissions={"tools": ["read", "edit"]}, default_skills=["carlo-ui-design"], default_packages=[],
            context_policy={"enable_thinking": True}, execution_policy={"max_tool_calls": 5},
        )
        session.add_all([reader, writer])
        await session.flush()
        resolved_reader = await resolve_agent_profile(session, reader, None)
        resolved_writer = await resolve_agent_profile(session, writer, None)

    assert resolved_reader.resolved_model.available_model_id == resolved_writer.resolved_model.available_model_id
    assert resolved_reader.tools == ()
    assert resolved_reader.effort == "off"
    assert resolved_writer.effort == "high"
    assert resolved_writer.tools == ("read", "edit")
    assert "carlo-ui-design" not in resolved_reader.skills
    assert "carlo-ui-design" in resolved_writer.skills
    assert resolved_reader.execution_policy == {}
    assert resolved_writer.execution_policy == {"max_tool_calls": 5}


@pytest.fixture
async def model_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(models.Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE agent_profile_packages, pi_packages, model_providers, "
                "available_models, pi_runtime_settings "
                "RESTART IDENTITY CASCADE"
            )
        )
        await connection.execute(
            text(
                "INSERT INTO pi_runtime_settings "
                "(id, compaction_enabled, reserve_percent, keep_recent_percent, default_packages, default_skills) "
                "VALUES (1, true, 10, 20, '[\"ponytail\"]', '[]')"
            )
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_planning_target_uses_configured_implementation_capacity(model_factory) -> None:
    module = importlib.import_module("carlo.model_providers")
    async with model_factory() as session:
        provider = models.ModelProvider(
            name="Local", slug="omlx", kind="openai-compatible", base_url="http://127.0.0.1:11435/v1",
        )
        model = models.AvailableModel(
            model_provider=provider, external_id="qwen3-coder-next", status="AVAILABLE",
            discovered_context_window=131_072, discovered_max_tokens=8_192,
        )
        session.add_all([provider, model])
        await session.flush()
        session.add(models.AgentProfile(
            name="implementation", provider="pi", available_model_id=model.id,
            permissions={}, default_skills=[], default_packages=[], context_policy={},
        ))
        await session.commit()

        target = await module.implementation_planning_target(session)

    assert target == {
        "model": "qwen3-coder-next",
        "usable_input_tokens": 117_965,
        "context_pack_budget_tokens": 91_751,
    }


@pytest.mark.asyncio
async def test_refresh_retains_missing_models_without_selecting_one(
    model_factory,
) -> None:
    module = importlib.import_module("carlo.model_providers")
    assert hasattr(module, "refresh_model_provider"), "catalog refresh is missing"
    cipher = module.CredentialCipher(b"x" * 32)
    encrypted = cipher.encrypt("omlx-local")
    async with model_factory() as session:
        provider = models.ModelProvider(
            name="Local OMLX",
            slug="omlx",
            kind="openai-compatible",
            base_url="http://127.0.0.1:11435/v1",
            credential_ciphertext=encrypted.ciphertext,
            credential_nonce=encrypted.nonce,
        )
        session.add(provider)
        await session.commit()
        provider_id = provider.id

    catalogs = iter(
        [
            [{"id": "old", "max_model_len": 65_536}],
            [{"id": "new", "max_model_len": 131_072}],
        ]
    )

    async def fetcher(_provider, api_key):
        assert api_key == "omlx-local"
        return module.parse_openai_models({"data": next(catalogs)})

    await module.refresh_model_provider(model_factory, cipher, provider_id, fetcher=fetcher)
    await module.refresh_model_provider(model_factory, cipher, provider_id, fetcher=fetcher)

    async with model_factory() as session:
        provider = await session.get(models.ModelProvider, provider_id)
        catalog = (
            await session.scalars(
                select(models.AvailableModel).order_by(models.AvailableModel.external_id)
            )
        ).all()
        assert [(model.external_id, model.status) for model in catalog] == [
            ("new", "AVAILABLE"),
            ("old", "UNAVAILABLE"),
        ]
        assert provider is not None
        assert provider.last_refresh_status == "SUCCESS"
        changes = (
            await session.scalars(
                select(models.Event)
                .where(models.Event.type == "model_provider.availability_changed")
                .order_by(models.Event.sequence)
            )
        ).all()
        assert changes[-1].payload == {
            "model_provider_id": provider_id,
            "available": ["new"],
            "unavailable": ["old"],
        }


@pytest.mark.asyncio
async def test_refresh_keyless_provider_does_not_require_a_cipher(model_factory) -> None:
    module = importlib.import_module("carlo.model_providers")
    async with model_factory() as session:
        provider = models.ModelProvider(
            name="Keyless Local",
            slug="keyless",
            kind="openai-compatible",
            base_url="http://127.0.0.1:11435/v1",
        )
        session.add(provider)
        await session.commit()
        provider_id = provider.id

    async def fetcher(_provider, api_key):
        assert api_key is None
        return module.parse_openai_models(
            {"data": [{"id": "local", "max_model_len": 65_536, "max_tokens": 8_192}]}
        )

    result = await module.refresh_model_provider(
        model_factory, None, provider_id, fetcher=fetcher
    )

    assert result.seen == 1


@pytest.mark.asyncio
async def test_periodic_refresh_only_runs_due_active_providers(model_factory) -> None:
    module = importlib.import_module("carlo.model_providers")
    assert hasattr(module, "refresh_due_model_providers"), (
        "periodic catalog refresh is missing"
    )
    cipher = module.CredentialCipher(b"x" * 32)
    encrypted = cipher.encrypt("key")
    now = datetime(2026, 8, 24, 12, tzinfo=UTC)
    async with model_factory() as session:
        session.add_all(
            [
                models.ModelProvider(
                    name="Due",
                    slug="due",
                    kind="openai-compatible",
                    base_url="http://due.test/v1",
                    credential_ciphertext=encrypted.ciphertext,
                    credential_nonce=encrypted.nonce,
                    last_refresh_attempt_at=now - timedelta(minutes=15),
                ),
                models.ModelProvider(
                    name="Recent",
                    slug="recent",
                    kind="openai-compatible",
                    base_url="http://recent.test/v1",
                    credential_ciphertext=encrypted.ciphertext,
                    credential_nonce=encrypted.nonce,
                    last_refresh_attempt_at=now - timedelta(minutes=14),
                ),
            ]
        )
        await session.commit()

    called: list[str] = []

    async def fetcher(provider, _api_key):
        called.append(provider.slug)
        return []

    count = await module.refresh_due_model_providers(
        model_factory, cipher, now=now, fetcher=fetcher
    )

    assert count == 1
    assert called == ["due"]


@pytest.mark.asyncio
async def test_refresh_records_wrong_encryption_key_without_losing_catalog(
    model_factory,
) -> None:
    module = importlib.import_module("carlo.model_providers")
    encrypted = module.CredentialCipher(b"x" * 32).encrypt("secret")
    async with model_factory() as session:
        provider = models.ModelProvider(
            name="Protected",
            slug="protected",
            kind="openai-compatible",
            base_url="http://protected.test/v1",
            credential_ciphertext=encrypted.ciphertext,
            credential_nonce=encrypted.nonce,
        )
        session.add(provider)
        await session.flush()
        session.add(
            models.AvailableModel(
                model_provider_id=provider.id,
                external_id="existing",
                status="AVAILABLE",
            )
        )
        await session.commit()
        provider_id = provider.id

    with pytest.raises(module.ModelProviderError, match="could not be decrypted"):
        await module.refresh_model_provider(
            model_factory,
            module.CredentialCipher(b"y" * 32),
            provider_id,
        )

    async with model_factory() as session:
        provider = await session.get(models.ModelProvider, provider_id)
        catalog = (await session.scalars(select(models.AvailableModel))).all()
        assert provider is not None
        assert provider.last_refresh_status == "FAILED"
        assert provider.last_refresh_error == "model provider credential could not be decrypted"
        assert [(item.external_id, item.status) for item in catalog] == [
            ("existing", "AVAILABLE")
        ]


@pytest.mark.asyncio
async def test_agent_profile_resolution_uses_concrete_model_and_task_override(
    model_factory,
) -> None:
    module = importlib.import_module("carlo.model_providers")
    cipher = module.CredentialCipher(b"x" * 32)
    encrypted = cipher.encrypt("runtime-secret")
    async with model_factory() as session:
        provider = models.ModelProvider(
            name="Local",
            slug="omlx",
            kind="openai-compatible",
            base_url="http://local.test/v1",
            credential_ciphertext=encrypted.ciphertext,
            credential_nonce=encrypted.nonce,
            compatibility={"supportsDeveloperRole": False},
        )
        default = models.AvailableModel(
            model_provider=provider,
            external_id="qwen",
            status="AVAILABLE",
            discovered_context_window=65_536,
            discovered_max_tokens=16_384,
        )
        override = models.AvailableModel(
            model_provider=provider,
            external_id="qwen-large",
            status="AVAILABLE",
            discovered_context_window=131_072,
            discovered_max_tokens=32_768,
        )
        profile = models.AgentProfile(
            name="implementation-resolver",
            provider="pi",
            permissions={"tools": ["read", "edit"]},
            default_skills=["carlo-ui-design"],
        )
        plan_profile = models.AgentProfile(
            name="plan",
            provider="pi",
            default_packages=["ponytail"],
            default_skills=["carlo-ui-design"],
        )
        complete_profile = models.AgentProfile(name="complete", provider="pi")
        runtime = await session.get(models.PiRuntimeSettings, 1)
        if runtime is None:
            runtime = models.PiRuntimeSettings(id=1)
            session.add(runtime)
        runtime.default_packages = ["ponytail"]
        runtime.default_skills = ["frontend-design"]
        session.add_all([provider, default, override, profile, plan_profile, complete_profile])
        await session.flush()
        profile.available_model_id = default.id
        plan_profile.available_model_id = default.id
        complete_profile.available_model_id = default.id
        await session.flush()

        resolved = await module.resolve_agent_profile(session, profile, cipher)
        profile.available_model_id = override.id
        await session.flush()
        task_resolved = await module.resolve_agent_profile(session, profile, cipher)
        plan_resolved = await module.resolve_agent_profile(session, plan_profile, cipher)
        complete_resolved = await module.resolve_agent_profile(
            session, complete_profile, cipher, default_tools=module.IMPLEMENTATION_TOOLS,
        )
        complete_profile.default_skills = ["carlo-ui-design"]
        customized_complete = await module.resolve_agent_profile(session, complete_profile, cipher)
        discovery_resolved = await module.resolve_agent_profile(
            session,
            plan_profile,
            cipher,
            workflow_skill="carlo-discovery",
        )
        historical = await module.resolve_agent_profile(
            session, plan_profile, cipher, extra_skills=("ponytail",)
        )

        assert resolved.resolved_model.external_id == "qwen"
        assert resolved.resolved_model.api_key == "runtime-secret"
        assert resolved.resolved_model.reserve_tokens == 16_384
        assert task_resolved.resolved_model.external_id == "qwen-large"
        assert task_resolved.resolved_model.keep_recent_tokens == 26_214
        assert task_resolved.tools == ("read", "edit")
        assert plan_resolved.skills == (
            "carlo-runtime",
            "carlo-planning",
            "frontend-design",
            "carlo-ui-design",
        )
        assert discovery_resolved.name == "plan"
        assert discovery_resolved.skills == (
            "carlo-runtime",
            "carlo-discovery",
            "frontend-design",
            "carlo-ui-design",
        )
        assert resolved.skills[0] == "carlo-runtime"
        assert resolved.packages == ("ponytail",)
        assert plan_resolved.packages == ("ponytail",)
        assert complete_resolved.skills == ("carlo-runtime", "carlo-planning", "frontend-design")
        assert customized_complete.skills == (*complete_resolved.skills, "carlo-ui-design")
        assert complete_resolved.tools == module.IMPLEMENTATION_TOOLS
        assert complete_resolved.packages == ("ponytail",)
        assert discovery_resolved.packages == ("ponytail",)
        runtime.default_skills = []
        default_implementation = await module.resolve_agent_profile(session, profile, cipher)
        visual_implementation = await module.resolve_agent_profile(
            session, profile, cipher, extra_skills=("frontend-design",),
        )
        assert "frontend-design" not in default_implementation.skills
        assert "frontend-design" in visual_implementation.skills
    assert historical.packages == ("ponytail",)
    assert "ponytail" not in historical.skills


@pytest.mark.asyncio
async def test_official_openai_provider_uses_responses_api(model_factory) -> None:
    module = importlib.import_module("carlo.model_providers")
    async with model_factory() as session:
        provider = models.ModelProvider(
            name="OpenAI",
            slug="openai",
            kind="openai-compatible",
            base_url="https://api.openai.com/v1",
        )
        model = models.AvailableModel(
            model_provider=provider,
            external_id="gpt-5.6-sol",
            status="AVAILABLE",
            discovered_context_window=65_536,
            discovered_max_tokens=16_384,
        )
        profile = models.AgentProfile(name="plan", provider="pi")
        session.add_all([provider, model, profile])
        await session.flush()
        profile.available_model_id = model.id

        resolved = await module.resolve_agent_profile(session, profile, None)

    assert resolved.resolved_model.api == "openai-responses"


@pytest.mark.asyncio
async def test_agent_profile_resolution_uses_database_packages(
    model_factory, tmp_path,
) -> None:
    module = importlib.import_module("carlo.model_providers")
    default_artifact = tmp_path / "pippo"
    profile_artifact = tmp_path / "profile-tools"
    default_artifact.mkdir()
    profile_artifact.mkdir()
    async with model_factory() as session:
        provider = models.ModelProvider(
            name="Local",
            slug="omlx",
            kind="openai-compatible",
            base_url="http://local.test/v1",
        )
        model = models.AvailableModel(
            model_provider=provider,
            external_id="qwen",
            status="AVAILABLE",
            discovered_context_window=65_536,
            discovered_max_tokens=16_384,
        )
        profile = models.AgentProfile(name="implementation", provider="pi")
        plan_profile = models.AgentProfile(name="plan", provider="pi")
        session.add_all([provider, model, profile, plan_profile])
        await session.flush()
        profile.available_model_id = model.id
        plan_profile.available_model_id = model.id
        default = models.PiPackage(
            source="npm:pippo",
            identity="npm:pippo",
            enabled=True,
            is_default=True,
            active_version="1.5.0",
            active_artifact_path=str(default_artifact),
            resources={"skills": ["pippo"]},
        )
        selected = models.PiPackage(
            source="git:github.com/owner/profile-tools",
            identity="git:github.com/owner/profile-tools",
            enabled=True,
            is_default=False,
            active_version="a" * 40,
            active_artifact_path=str(profile_artifact),
            resources={"skills": ["profile-tools"]},
        )
        superpowers = models.PiPackage(
            source="git:github.com/obra/superpowers",
            identity="superpowers",
            enabled=True,
            is_default=True,
            active_version="b" * 40,
            active_artifact_path=str(default_artifact),
            resources={"skills": ["brainstorming"]},
        )
        session.add_all([default, selected, superpowers])
        await session.flush()
        session.add(
            models.AgentProfilePackage(
                agent_profile_id=profile.id, package_id=selected.id
            )
        )
        await session.flush()

        resolved = await module.resolve_agent_profile(session, profile, None)
        resolved_plan = await module.resolve_agent_profile(session, plan_profile, None)

    assert [package.identity for package in resolved.packages] == [
        "git:github.com/owner/profile-tools",
        "npm:pippo",
        "superpowers",
    ]
    assert resolved.packages[1].version == "1.5.0"
    assert resolved.packages[1].artifact_path == str(default_artifact)
    assert [package.identity for package in resolved_plan.packages] == ["npm:pippo"]


@pytest.mark.asyncio
async def test_agent_profile_resolution_rejects_unconfigured_and_bad_catalog(
    model_factory,
) -> None:
    module = importlib.import_module("carlo.model_providers")
    cipher = module.CredentialCipher(b"x" * 32)
    async with model_factory() as session:
        unconfigured = models.AgentProfile(name="unconfigured-resolver", provider="pi")
        provider = models.ModelProvider(
            name="Broken",
            slug="broken",
            kind="openai-compatible",
            base_url="http://broken.test/v1",
            active=False,
        )
        model = models.AvailableModel(
            model_provider=provider,
            external_id="missing-limits",
            status="UNAVAILABLE",
        )
        broken = models.AgentProfile(
            name="broken-resolver", provider="pi", available_model_id=None
        )
        legacy = models.AgentProfile(
            name="legacy-resolver",
            provider="pi",
            available_model_id=None,
            default_skills=["/tmp/untrusted-skill"],
        )
        session.add_all([unconfigured, provider, model, broken, legacy])
        await session.flush()
        broken.available_model_id = model.id
        legacy.available_model_id = model.id
        await session.flush()

        with pytest.raises(module.ModelProviderError, match="no managed model"):
            await module.resolve_agent_profile(session, unconfigured, cipher)
        with pytest.raises(module.ModelProviderError, match="inactive"):
            await module.resolve_agent_profile(session, broken, cipher)
        provider.active = True
        model.status = "AVAILABLE"
        model.discovered_context_window = 65_536
        model.discovered_max_tokens = 16_384
        with pytest.raises(module.ModelProviderError, match="unknown skills"):
            await module.resolve_agent_profile(session, legacy, cipher)
