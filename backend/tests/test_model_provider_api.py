import base64
import logging
import os
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from carlo.admin import bootstrap_admin
from carlo.api import create_app
from carlo.auth import hash_password
from carlo.config import Settings
from carlo.model_providers import CredentialCipher
from carlo.models import (
    AgentProfile,
    AgentProfilePackage,
    AvailableModel,
    Attempt,
    Base,
    Event,
    ModelProvider,
    PiPackage,
    Project,
    Task,
    User,
)
from carlo.pi_packages import InstalledPiPackage
from carlo.provider_balance import BalanceHttpResponse
from tests.fakes import FakeProvider
from carlo.model_usage import record_model_usage
from carlo.provider import AgentResult


@pytest.mark.asyncio
async def test_task_costs_sum_parent_children_and_unknown_calls_without_history_backfill(settings_app):
    app, factory, _ = settings_app
    async with factory() as session:
        project = Project(name="Costs", key="CST", repository_path="/tmp/costs")
        parent = Task(id="CST-1", project=project, sequence=1, title="Parent", goal="Build")
        child = Task(id="CST-2", project=project, sequence=2, title="Child", goal="Build", parent=parent, subtask_position=0)
        unrelated = Task(id="CST-3", project=project, sequence=3, title="Other", goal="Other")
        session.add_all([project, parent, child, unrelated])
        await session.commit()
        payload = {"usage_key": "plan:1", "recorded_at": "2026-11-14T22:00:00+00:00", "profile": "plan", "model_provider": "gpt", "model": "example", "cost_usd": "0.01", "input_tokens": 100}
        await record_model_usage(session, parent.id, payload)
        await record_model_usage(session, child.id, {**payload, "usage_key": "child:1", "profile": "implementation", "cost_usd": "0.02"})
        await record_model_usage(session, child.id, {**payload, "usage_key": "child:1", "cost_usd": "999"})
        await record_model_usage(session, child.id, {**payload, "usage_key": "child:2", "cost_usd": None})
        await record_model_usage(session, unrelated.id, {**payload, "usage_key": "unrelated:1", "cost_usd": "999"})
        session.add(Event(task_id=parent.id, type="pi.step", payload={"cost_usd": "999"}))
        await session.commit()
        recorded = await session.scalar(select(Event).where(Event.task_id == child.id, Event.type == "model.usage"))
        assert recorded.payload["parent_task_id"] == parent.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        parent_view = await client.get("/api/tasks/CST-1")
        child_view = await client.get("/api/tasks/CST-2")
    assert parent_view.status_code == child_view.status_code == 200
    total = parent_view.json()["model_cost"]
    assert total["cost_usd"] == "0.03"
    assert (total["calls"], total["priced_calls"], total["unpriced_calls"]) == (3, 2, 1)
    assert total["input_tokens"] == 300
    assert child_view.json()["model_cost"]["cost_usd"] == "0.02"
    rows = {row["task_id"]: row for row in total["by_task"]}
    assert rows["CST-1"]["is_parent"] is True
    assert rows["CST-1"]["cost_usd"] == "0.01"
    assert rows["CST-2"]["calls"] == 2
    assert rows["CST-2"]["unpriced_calls"] == 1
    assert rows["CST-2"]["cost_usd"] == "0.02"
    assert "CST-3" not in rows
    assert "by_task" not in child_view.json()["model_cost"]


@pytest.mark.asyncio
async def test_parent_cost_breakdown_preserves_superseded_subscription_and_empty_children(settings_app):
    from datetime import UTC, datetime
    from decimal import Decimal

    app, factory, _ = settings_app
    async with factory() as session:
        project = Project(name="Breakdown", key="BRK", repository_path="/tmp/breakdown")
        parent = Task(id="BRK-1", project=project, sequence=1, title="Parent", goal="Build")
        replaced = Task(id="BRK-2", project=project, sequence=2, title="Old child", goal="Build", parent=parent, superseded_at=datetime.now(UTC))
        subscribed = Task(id="BRK-3", project=project, sequence=3, title="Subscription child", goal="Build", parent=parent)
        empty = Task(id="BRK-4", project=project, sequence=4, title="Not started", goal="Build", parent=parent)
        session.add_all([project, parent, replaced, subscribed, empty])
        await session.commit()
        base = {"recorded_at": "2026-12-05T12:00:00+00:00", "profile": "plan", "input_tokens": 100, "output_tokens": 10}
        await record_model_usage(session, parent.id, {**base, "usage_key": "parent:1", "cost_usd": "0.01"})
        # Ownership is the event's task_id, never a self-reported payload field.
        await record_model_usage(session, replaced.id, {**base, "usage_key": "old:1", "cost_usd": "0.02", "task_id": parent.id})
        await record_model_usage(session, subscribed.id, {**base, "usage_key": "sub:1", "cost_usd": None, "cost_source": "subscription"})
        # The same response reported again on another task must not be charged twice.
        await record_model_usage(session, empty.id, {**base, "usage_key": "parent:1", "cost_usd": "99"})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        total = (await client.get("/api/tasks/BRK-1")).json()["model_cost"]
    rows = {row["task_id"]: row for row in total["by_task"]}
    assert total["calls"] == 3
    assert total["cost_usd"] == "0.03"
    assert sum(Decimal(row["cost_usd"] or "0") for row in rows.values()) == Decimal(total["cost_usd"])
    assert sum(row["calls"] for row in rows.values()) == total["calls"]
    assert rows["BRK-2"]["superseded"] is True
    assert rows["BRK-2"]["cost_usd"] == "0.02"
    assert rows["BRK-3"]["subscription_calls"] == 1
    assert rows["BRK-3"]["unpriced_calls"] == 0
    assert rows["BRK-3"]["cost_usd"] is None
    assert rows["BRK-4"]["calls"] == 0
    assert rows["BRK-4"]["cost_usd"] is None


@pytest.mark.asyncio
async def test_failed_planning_preserves_the_cost_of_each_format_retry(settings_app, monkeypatch, tmp_path):
    app, factory, _ = settings_app
    async with factory() as session:
        provider = ModelProvider(name="Test", slug="test", kind="openai-compatible", base_url="http://model.test/v1")
        model = AvailableModel(model_provider=provider, external_id="example", discovered_context_window=65536, discovered_max_tokens=16384)
        project = Project(name="Plan", key="PLN", repository_path=str(tmp_path))
        task = Task(id="PLN-1", project=project, sequence=1, title="Plan", goal="Build")
        profile = AgentProfile(name="plan", provider="pi", available_model_id=None)
        session.add_all([provider, model, project, task, profile])
        await session.flush()
        profile.available_model_id = model.id
        await session.commit()

    async def invalid_plan(self, profile, instruction, cwd, session_id, on_event=None):
        await on_event({"type": "model.usage", "payload": {
            "usage_key": session_id, "recorded_at": "2026-11-14T22:00:00+00:00", "profile": "plan",
            "model_provider": "test", "model": "example", "cost_usd": "0.01",
        }})
        await on_event({"type": "agent.execution_completed", "payload": {
            "profile": "plan", "provider": "test", "model": "example",
            "session_id": session_id, "duration_seconds": 2.0, "outcome": "completed",
        }})
        return AgentResult(session_id, 'invalid plan', (), 0)

    monkeypatch.setattr(FakeProvider, 'run', invalid_plan)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers['Origin'] = 'http://test'
        result = await client.post('/api/tasks/PLN-1/plan')
        assert result.status_code == 502
        result = await client.get('/api/tasks/PLN-1')
    assert result.json()['model_cost']['calls'] == 3
    assert result.json()['model_cost']['cost_usd'] == '0.03'
    assert result.json()['agent_metrics']['jobs'] == 3
    assert result.json()['agent_metrics']['completed'] == 3
    assert result.json()['agent_metrics']['duration_seconds'] == 6.0


@pytest.mark.asyncio
async def test_task_exposes_actual_agent_transitions(settings_app):
    app, factory, _ = settings_app
    async with factory() as session:
        project = Project(name="Agents", key="AGT", repository_path="/tmp/agents")
        parent = Task(id="AGT-1", project=project, sequence=1, title="Parent", goal="Build")
        task = Task(id="AGT-2", project=project, sequence=2, title="Task", goal="Build", parent=parent, subtask_position=0)
        session.add_all([project, parent, task])
        await session.flush()
        session.add(Event(task=parent, type="agent.selected", payload={
            "profile_id": 11, "profile": "plan", "provider": "openai",
            "model": "gpt", "session_id": "planning",
        }))
        await session.flush()
        session.add(Event(task=task, type="agent.selected", payload={
            "profile_id": 12, "profile": "implementation", "provider": "omlx",
            "model": "qwen", "session_id": "attempt-1",
        }))
        await session.flush()
        session.add(Event(task=task, type="agent.selected", payload={
            "profile_id": 13, "profile": "coder-expert", "provider": "openrouter",
            "model": "deepseek", "session_id": "attempt-2",
            "configuration_id": "config-expert", "configuration": {"effort": "high"},
        }))
        session.add_all([
            Attempt(task_id=task.id, number=1, instruction="First attempt", provider_session_id="attempt-1", outcome="validation_failed"),
            Attempt(task_id=task.id, number=2, instruction="Retry", provider_session_id="attempt-2", outcome="verified"),
            Event(task=parent, type="agent.execution_completed", payload={
                "profile": "plan", "provider": "openai", "model": "gpt",
                "session_id": "planning", "duration_seconds": 1, "outcome": "completed",
            }),
            Event(task=task, type="agent.execution_failed", payload={
                "profile": "implementation", "provider": "omlx", "model": "qwen",
                "session_id": "attempt-1", "duration_seconds": 2, "outcome": "failed",
            }),
            Event(task=task, type="agent.execution_completed", payload={
                "profile": "coder-expert", "provider": "openrouter", "model": "deepseek",
                "session_id": "attempt-2", "duration_seconds": 3, "outcome": "completed", "retry": True,
            }),
        ])
        await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        response = await client.get("/api/tasks/AGT-2")
        parent_response = await client.get("/api/tasks/AGT-1")
    view = response.json()
    assert view["agent_execution"]["profile"] == "coder-expert"
    assert view["agent_execution"]["model"] == "deepseek"
    assert view["agent_execution"]["recorded_at"]
    assert view["agent_execution"]["task_id"] == "AGT-2"
    assert view["agent_execution"]["configuration_id"] == "config-expert"
    assert view["agent_execution"]["configuration"] == {"effort": "high"}
    assert view["agent_metrics"]["jobs"] == 2
    assert view["agent_metrics"]["failed"] == 1
    assert view["agent_metrics"]["verified"] == 1
    assert view["agent_metrics"]["validation_failed"] == 1
    groups = {entry["profile"]: entry for entry in view["agent_metrics"]["by_profile"]}
    assert groups["implementation"]["validation_failed"] == 1
    assert groups["coder-expert"]["verified"] == 1
    assert [entry["profile"] for entry in view["agent_history"]] == ["implementation", "coder-expert"]
    parent_view = parent_response.json()
    assert parent_view["agent_execution"]["profile"] == "coder-expert"
    assert parent_view["agent_execution"]["task_id"] == "AGT-2"
    assert [entry["task_id"] for entry in parent_view["agent_history"]] == ["AGT-1", "AGT-2", "AGT-2"]
    assert parent_view["agent_metrics"]["jobs"] == 3
    assert parent_view["agent_metrics"]["completed"] == 2
    assert parent_view["agent_metrics"]["duration_seconds"] == 6.0
    assert parent_view["agent_metrics"]["verified"] == 1
    assert parent_view["agent_metrics"]["validation_failed"] == 1
    planning = next(entry for entry in parent_view["agent_metrics"]["by_profile"] if entry["profile"] == "plan")
    assert planning["verified"] == planning["validation_failed"] == 0


@pytest.mark.asyncio
async def test_task_recovers_captured_unpriced_usage_without_mutating_events(settings_app, monkeypatch):
    app, factory, _ = settings_app
    monkeypatch.setattr("carlo.api.model_pricing", lambda *args: (
        {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}, "pi:openai",
    ))
    async with factory() as session:
        provider = ModelProvider(name="GPT", slug="gpt", kind="openai-compatible", base_url="https://api.openai.com/v1")
        project = Project(name="Recover", key="RCV", repository_path="/tmp/recover")
        task = Task(id="RCV-1", project=project, sequence=1, title="Task", goal="Build")
        session.add_all([provider, project, task])
        await session.flush()
        session.add(Event(task=task, type="model.usage", payload={
            "usage_key": "response-1", "model_provider": "gpt", "model": "gpt-6.1-sol",
            "recorded_at": "2026-11-15T10:00:00+00:00",
            "profile": "implementation", "pricing": None, "cost_usd": None,
            "input_tokens": 1000, "output_tokens": 1000, "cache_read_tokens": 10000,
            "cache_write_tokens": 0,
        }))
        await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        response = await client.get("/api/tasks/RCV-1")
    cost = response.json()["model_cost"]
    assert cost["cost_usd"] == "0.013"
    assert cost["recovered_calls"] == 1
    assert cost["unpriced_calls"] == 0
    async with factory() as session:
        event = await session.scalar(select(Event).where(Event.task_id == "RCV-1", Event.type == "model.usage"))
        assert event.payload["cost_usd"] is None
        assert event.payload["pricing"] is None


class FakePackageManager:
    async def install(self, source: str) -> InstalledPiPackage:
        identity = source.split("@", 1)[0]
        return InstalledPiPackage(
            identity, source, "1.5.0", f"/tmp/{identity.replace(':', '-')}", {"skills": ["pippo"]}
        )


async def test_delivery_standards_inherit_and_override_per_project(settings_app, tmp_path):
    from carlo.model_providers import resolve_agent_profile
    from tests.fakes import add_managed_profiles

    app, factory, _ = settings_app
    skill = tmp_path / "skills" / "example-deploy" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Use deployments/<app>/chart")
    (tmp_path / "package.json").write_text('{"name":"example","pi":{"skills":["./skills"]}}')
    async with factory() as session:
        profiles = await add_managed_profiles(session, "plan")
        project = Project(name="Example", key="EX", repository_path=str(tmp_path))
        package = PiPackage(source="git:example", identity="git:example", active_version="abc",
                            active_artifact_path=str(tmp_path), resources={"skills": ["example-deploy"]})
        session.add_all([project, package])
        await session.commit()
        selection = f"{package.id}:example-deploy"
        pipeline = f"/api/projects/{project.id}/pipeline"
        profile_id = profiles["plan"].id

    async def resolve():
        async with factory() as session:
            return await resolve_agent_profile(session, await session.get(AgentProfile, profile_id),
                                               None, project=await session.get(Project, project.id))

    assert (await resolve()).standards["deployment"] == "carlo-deploy"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        defaults = {"standards": {"deployment": selection}}
        assert (await client.patch("/api/settings/pi", json=defaults)).status_code == 200
        path = f"/api/settings/pi-packages/{package.id}"
        assert (await client.patch(path, json={"enabled": False})).status_code == 409
        assert (await client.delete(path)).status_code == 409
        profile = await resolve()
        assert profile.standard_instructions["deployment"] == skill.read_text()
        assert profile.standards["development"] == "carlo-development"
        assert package.identity not in [item.identity for item in profile.packages]
        assert (await client.get(pipeline)).json()["defaults"]["deployment"] == selection
        invalid = {"standards": {"deployment": "/tmp/SKILL.md"}}
        assert (await client.put(pipeline, json=invalid)).status_code == 422
        assert (await client.put(pipeline, json={"standards": {"deployment": "carlo-deploy"}})).status_code == 200
        assert "deploy/helm" in (await resolve()).standard_instructions["deployment"]
        assert (await client.put(pipeline, json={"standards": {"deployment": "disabled"}})).status_code == 200
        assert (await client.put(pipeline, json={})).status_code == 200
        assert (await resolve()).standards["deployment"] == "disabled"
        assert (await client.put(pipeline, json={"standards": {}})).status_code == 200
        assert (await resolve()).standards["deployment"] == selection


@pytest.fixture
async def settings_app() -> AsyncIterator[tuple[object, async_sessionmaker[AsyncSession], str]]:
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE notification_deliveries, notification_cursors, login_failures, "
                "user_sessions, project_memberships, users, events, validation_runs, "
                "escalations, attempts, plan_revisions, tasks, projects, agent_profiles, "
                "agent_profile_packages, pi_packages, available_models, model_providers, pi_runtime_settings "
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
    async with factory() as session:
        session.add_all(
            [
                PiPackage(source="git:superpowers", identity="superpowers", enabled=False, is_default=False, active_version="a" * 40, active_artifact_path="/tmp/superpowers"),
                PiPackage(source="git:ponytail", identity="ponytail", enabled=True, is_default=True, active_version="b" * 40, active_artifact_path="/tmp/ponytail"),
            ]
        )
        await session.commit()
    await bootstrap_admin(factory, "admin", "admin-password")
    key = base64.b64encode(b"k" * 32).decode()
    app = create_app(
        factory,
        FakeProvider("{}"),
        Settings(app_origin="http://test", credential_encryption_key=key),
        package_manager=FakePackageManager(),
    )
    yield app, factory, key
    await engine.dispose()


@pytest.mark.asyncio
async def test_admin_manages_explicit_pi_package_sources(settings_app) -> None:
    app, _, _ = settings_app
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        created = await client.post(
            "/api/settings/pi-packages",
            json={"source": "npm:pippo", "is_default": True},
        )
        duplicate = await client.post(
            "/api/settings/pi-packages",
            json={"source": "npm:pippo@2.0.0", "is_default": False},
        )
        invalid = await client.post(
            "/api/settings/pi-packages",
            json={"source": "/tmp/local-package", "is_default": False},
        )
        package_id = created.json()["id"]
        refreshed = await client.post(f"/api/settings/pi-packages/{package_id}/update")
        disabled = await client.patch(
            f"/api/settings/pi-packages/{package_id}", json={"enabled": False}
        )
        deleted = await client.delete(f"/api/settings/pi-packages/{package_id}")
        packages = await client.get("/api/settings/pi-packages")

    assert created.status_code == 201
    assert {
        key: created.json()[key]
        for key in ("identity", "is_default", "pinned", "active_version", "last_update_status")
    } == {
        "identity": "npm:pippo",
        "is_default": True,
        "pinned": False,
        "active_version": "1.5.0",
        "last_update_status": "SUCCESS",
    }
    assert duplicate.status_code == 409
    assert invalid.status_code == 422
    assert refreshed.status_code == 200
    assert disabled.json()["enabled"] is False
    assert deleted.status_code == 204
    assert "npm:pippo" not in {package["identity"] for package in packages.json()}


@pytest.mark.asyncio
async def test_cannot_delete_pi_package_assigned_to_profile(settings_app) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        package = await session.scalar(
            select(PiPackage).where(PiPackage.identity == "ponytail")
        )
        profile = AgentProfile(name="implementation", provider="pi")
        session.add(profile)
        await session.flush()
        session.add(
            AgentProfilePackage(agent_profile_id=profile.id, package_id=package.id)
        )
        await session.commit()
        package_id = package.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        response = await client.delete(f"/api/settings/pi-packages/{package_id}")

    assert response.status_code == 409
    assert response.json()["detail"] == "Pi package is assigned to an agent profile"
    async with factory() as session:
        assert await session.get(PiPackage, package_id) is not None


@pytest.mark.asyncio
async def test_model_provider_api_encrypts_and_never_returns_credentials(
    settings_app,
) -> None:
    app, factory, key = settings_app
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        response = await client.post(
            "/api/settings/model-providers",
            json={
                "name": "Local OMLX",
                "slug": "omlx",
                "kind": "openai-compatible",
                "base_url": "http://127.0.0.1:11435/v1",
                "api_key": "omlx-local",
            },
        )
        assert response.status_code == 201
        body = response.json()
        assert body["credential_configured"] is True
        assert body["credential_hint"] == "…ocal"
        assert "api_key" not in body
        assert "omlx-local" not in response.text

        listed = await client.get("/api/settings/model-providers")
        assert listed.status_code == 200
        assert listed.json() == [body]
        assert "omlx-local" not in listed.text

    async with factory() as session:
        provider = await session.scalar(select(ModelProvider))
        assert provider is not None
        assert provider.credential_ciphertext != b"omlx-local"
        assert CredentialCipher.from_base64(key).decrypt(
            provider.credential_ciphertext, provider.credential_nonce
        ) == "omlx-local"


@pytest.mark.asyncio
async def test_model_provider_api_accepts_keyless_local_endpoint(settings_app) -> None:
    app, factory, _ = settings_app
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        response = await client.post(
            "/api/settings/model-providers",
            headers={"Origin": "http://test"},
            json={
                "name": "Keyless OMLX",
                "slug": "keyless-omlx",
                "base_url": "http://127.0.0.1:11435/v1",
            },
        )

    assert response.status_code == 201
    assert response.json()["credential_configured"] is False
    async with factory() as session:
        provider = await session.scalar(
            select(ModelProvider).where(ModelProvider.slug == "keyless-omlx")
        )
        assert provider is not None
        assert provider.credential_ciphertext is None
        assert provider.credential_nonce is None


@pytest.mark.asyncio
async def test_model_and_pi_settings_api_exposes_effective_context_preview(
    settings_app,
) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        provider = ModelProvider(
            name="Local",
            slug="local",
            kind="openai-compatible",
            base_url="http://local.test/v1",
        )
        model = AvailableModel(
            model_provider=provider,
            external_id="qwen",
            status="AVAILABLE",
            discovered_context_window=65_536,
            discovered_max_tokens=16_384,
        )
        session.add_all([provider, model])
        await session.commit()
        model_id = model.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"

        listed = await client.get("/api/settings/models")
        assert listed.status_code == 200
        assert listed.json()[0]["effective_context_window"] == 65_536
        assert listed.json()[0]["reserve_tokens"] == 16_384
        assert listed.json()[0]["keep_recent_tokens"] == 13_107

        updated = await client.patch(
            f"/api/settings/models/{model_id}",
            json={"context_window_override": 131_072, "max_tokens_override": 32_768},
        )
        assert updated.status_code == 200
        assert updated.json()["effective_context_window"] == 131_072
        assert updated.json()["reserve_tokens"] == 32_768
        assert updated.json()["keep_recent_tokens"] == 26_214

        pi_settings = await client.patch(
            "/api/settings/pi",
            json={"reserve_percent": 15, "keep_recent_percent": 25},
        )
        assert pi_settings.status_code == 200
        assert pi_settings.json() == {
            "standards": {},
            "compaction_enabled": True,
            "reserve_percent": 15,
            "keep_recent_percent": 25,
            "default_packages": ["ponytail"],
            "default_skills": [],
        }


@pytest.mark.asyncio
async def test_available_model_without_reported_context_requires_override(
    settings_app,
) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        provider = ModelProvider(
            name="Compatible",
            slug="compatible",
            kind="openai-compatible",
            base_url="http://compatible.test/v1",
        )
        model = AvailableModel(
            model_provider=provider,
            external_id="unknown-limits",
            status="AVAILABLE",
        )
        profile = AgentProfile(name="brief", provider="pi")
        session.add_all([provider, model, profile])
        await session.commit()
        model_id = model.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        listed = await client.get("/api/settings/models")
        selected = await client.patch(
            "/api/agent-profiles/brief",
            json={"available_model_id": model_id},
        )
        updated = await client.patch(
            f"/api/settings/models/{model_id}",
            json={"context_window_override": 131_072},
        )
        selected_after_override = await client.patch(
            "/api/agent-profiles/brief",
            json={"available_model_id": model_id},
        )

    entry = next(item for item in listed.json() if item["id"] == model_id)
    assert entry["effective_context_window"] is None
    assert entry["effective_max_tokens"] == 16_384
    assert entry["selectable"] is False
    assert selected.status_code == 409
    assert updated.json()["effective_context_window"] == 131_072
    assert selected_after_override.status_code == 200


@pytest.mark.asyncio
async def test_agent_profile_shows_model_context_and_allows_a_profile_cap(settings_app) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        provider = ModelProvider(name="Local", slug="omlx", kind="openai-compatible", base_url="http://local.test/v1")
        model = AvailableModel(model_provider=provider, external_id="qwen", status="AVAILABLE", discovered_context_window=262_144, discovered_max_tokens=16_384)
        profile = AgentProfile(name="implementation", provider="pi")
        session.add_all([provider, model, profile])
        await session.commit()
        model_id = model.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        selected = await client.patch("/api/agent-profiles/implementation", json={"available_model_id": model_id})
        assert selected.status_code == 200
        limits = selected.json()["context_limits"]
        assert limits["context_window"] == 262_144
        assert limits["context_pack_budget_tokens"] == 183_502

        capped = await client.patch("/api/agent-profiles/implementation", json={"context_policy": {"context_window_tokens": 65_536}})
        assert capped.status_code == 200
        assert capped.json()["context_limits"]["context_window"] == 65_536
        assert capped.json()["context_limits"]["context_pack_budget_tokens"] == 36_045
        listed = await client.get("/api/agent-profiles")
        assert listed.json()[0]["context_limits"] == capped.json()["context_limits"]

        invalid = await client.patch("/api/agent-profiles/implementation", json={"context_policy": {"context_window_tokens": 8_000}})
        assert invalid.status_code == 422
        non_power_of_two = await client.patch("/api/agent-profiles/implementation", json={"context_policy": {"context_window_tokens": 48_000}})
        assert non_power_of_two.status_code == 422
        invalid_model = await client.patch(f"/api/settings/models/{model_id}", json={"max_tokens_override": 65_536})
        assert invalid_model.status_code == 422
        invalid_global = await client.patch("/api/settings/pi", json={"keep_recent_percent": 80})
        assert invalid_global.status_code == 422


@pytest.mark.asyncio
async def test_profile_execution_policy_round_trip_and_inheritance(settings_app) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        session.add(AgentProfile(name="implementation", provider="pi"))
        await session.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        policy = {"max_attempts": 2, "max_escalations": 0, "max_tool_calls": 15, "max_cost_usd": "0.50"}
        result = await client.patch("/api/agent-profiles/implementation", json={"execution_policy": policy})
        assert result.status_code == 200
        assert result.json()["execution_policy"] == {**policy, "max_cost_usd": "0.5"}
        unchanged = await client.patch("/api/agent-profiles/implementation", json={"effort": "high"})
        assert unchanged.json()["execution_policy"] == result.json()["execution_policy"]
        listed = await client.get("/api/agent-profiles")
        assert listed.json()[0]["execution_policy"] == result.json()["execution_policy"]
        for invalid in (None, {"max_attempts": False}, {"max_cost_usd": "NaN"}, {"extra": 1}):
            rejected = await client.patch("/api/agent-profiles/implementation", json={"execution_policy": invalid})
            assert rejected.status_code == 422
        cleared = await client.patch("/api/agent-profiles/implementation", json={"execution_policy": {}})
        assert cleared.json()["execution_policy"] == {}


@pytest.mark.asyncio
async def test_invalid_reported_limits_do_not_break_the_model_catalog(
    settings_app,
) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        provider = ModelProvider(
            name="Broken metadata",
            slug="broken-metadata",
            kind="openai-compatible",
            base_url="http://broken.test/v1",
        )
        session.add(
            AvailableModel(
                model_provider=provider,
                external_id="one-token-context",
                status="AVAILABLE",
                discovered_context_window=1,
            )
        )
        await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        response = await client.get("/api/settings/models")

    assert response.status_code == 200
    assert response.json()[0]["selectable"] is False


@pytest.mark.asyncio
async def test_compaction_incompatible_model_cannot_be_selected(
    settings_app,
) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        provider = ModelProvider(
            name="Tight context",
            slug="tight-context",
            kind="openai-compatible",
            base_url="http://tight.test/v1",
        )
        model = AvailableModel(
            model_provider=provider,
            external_id="tight-model",
            status="AVAILABLE",
            discovered_context_window=100,
            discovered_max_tokens=90,
        )
        session.add_all([provider, model, AgentProfile(name="brief", provider="pi")])
        await session.commit()
        model_id = model.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        response = await client.patch(
            "/api/agent-profiles/brief",
            headers={"Origin": "http://test"},
            json={"available_model_id": model_id},
        )

    assert response.status_code == 409


@pytest.mark.asyncio
async def test_agent_profiles_select_known_skills_and_keep_core_skills(
    settings_app,
) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        session.add(AgentProfile(name="plan", provider="pi", default_skills=[]))
        await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        catalog = await client.get("/api/settings/skills")
        packages = await client.get("/api/settings/packages")
        defaults = await client.get("/api/settings/pi")
        saved_defaults = await client.patch(
            "/api/settings/pi",
            json={
                "default_packages": ["ponytail"],
                "default_skills": ["carlo-ui-design"],
            },
        )
        updated = await client.patch(
            "/api/agent-profiles/plan",
            json={
                "default_packages": ["ponytail"],
                "default_skills": ["carlo-ui-design"],
            },
        )
        unknown = await client.patch(
            "/api/agent-profiles/plan",
            json={"default_skills": ["not-installed"]},
        )
        null_skills = await client.patch(
            "/api/agent-profiles/plan",
            json={"default_skills": None},
        )

    skills = {item["name"]: item for item in catalog.json()}
    assert skills["carlo-ui-design"]["source"] == "carlo"
    assert skills["frontend-design"]["source"] == "managed"
    assert skills["frontend-design"]["required_profiles"] == []
    assert skills["carlo-planning"]["required_profiles"] == ["complete", "plan", "technical-plan"]
    assert skills["carlo-runtime"]["required_profiles"] == ["complete"]
    assert skills["carlo-rework"]["required_profiles"] == []
    assert {item["name"] for item in packages.json()} == {"ponytail"}
    assert defaults.json()["default_packages"] == ["ponytail"]
    assert saved_defaults.json()["default_skills"] == ["carlo-ui-design"]
    assert updated.status_code == 200
    assert updated.json()["default_packages"] == ["ponytail"]
    assert updated.json()["default_skills"] == [
        "carlo-planning",
        "carlo-ui-design",
    ]
    assert unknown.status_code == 422
    assert null_skills.status_code == 422


@pytest.mark.asyncio
async def test_provider_update_retains_or_replaces_secret(
    settings_app,
) -> None:
    app, factory, key = settings_app
    cipher = CredentialCipher.from_base64(key)
    original = cipher.encrypt("original-secret")
    async with factory() as session:
        provider = ModelProvider(
            name="Local",
            slug="local",
            kind="openai-compatible",
            base_url="http://local.test/v1",
            credential_ciphertext=original.ciphertext,
            credential_nonce=original.nonce,
            credential_hint="…cret",
        )
        model = AvailableModel(
            model_provider=provider,
            external_id="qwen",
            status="AVAILABLE",
            discovered_context_window=65_536,
            discovered_max_tokens=16_384,
        )
        session.add_all([provider, model])
        await session.commit()
        provider_id, model_id = provider.id, model.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        retained = await client.patch(
            f"/api/settings/model-providers/{provider_id}",
            json={"name": "Renamed"},
        )
        assert retained.status_code == 200
        assert "default_model_id" not in retained.json()
        rejected = await client.patch(
            f"/api/settings/model-providers/{provider_id}",
            json={"api_key": None},
        )
        assert rejected.status_code == 422
        replaced = await client.patch(
            f"/api/settings/model-providers/{provider_id}",
            json={"api_key": "replacement"},
        )
        assert replaced.status_code == 200
        assert replaced.json()["credential_hint"] == "…ment"

    async with factory() as session:
        provider = await session.get(ModelProvider, provider_id)
        assert provider is not None
        assert provider.name == "Renamed"
        assert cipher.decrypt(
            provider.credential_ciphertext, provider.credential_nonce
        ) == "replacement"


@pytest.mark.asyncio
async def test_only_agent_profiles_select_models(
    settings_app,
) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        provider = ModelProvider(
            name="Local",
            slug="local",
            kind="openai-compatible",
            base_url="http://local.test/v1",
        )
        model = AvailableModel(
            model_provider=provider,
            external_id="qwen",
            status="AVAILABLE",
            discovered_context_window=65_536,
            discovered_max_tokens=16_384,
        )
        profile = AgentProfile(name="implementation", provider="pi")
        project = Project(name="Project", key="MOD", repository_path="/tmp/mod")
        task = Task(
            id="MOD-1",
            project=project,
            sequence=1,
            title="Model override",
            goal="Use OpenRouter",
        )
        session.add_all([provider, model, profile, task])
        await session.flush()
        await session.commit()
        model_id = model.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        profile_response = await client.patch(
            "/api/agent-profiles/implementation",
            json={"available_model_id": model_id},
        )
        assert profile_response.status_code == 200
        assert "model_provider_id" not in profile_response.json()
        assert profile_response.json()["available_model_id"] == model_id

        task_response = await client.patch(
            "/api/tasks/MOD-1/model",
            json={"available_model_id": model_id},
        )
        assert task_response.status_code in {404, 405}
        task_response = await client.get("/api/tasks/MOD-1")
        assert "available_model_id" not in task_response.json()


@pytest.mark.asyncio
async def test_model_provider_refresh_action_is_explicit_and_auditable(
    settings_app, monkeypatch
) -> None:
    app, factory, key = settings_app
    cipher = CredentialCipher.from_base64(key)
    encrypted = cipher.encrypt("secret")
    async with factory() as session:
        provider = ModelProvider(
            name="Local",
            slug="local",
            kind="openai-compatible",
            base_url="http://local.test/v1",
            credential_ciphertext=encrypted.ciphertext,
            credential_nonce=encrypted.nonce,
        )
        session.add(provider)
        await session.commit()
        provider_id = provider.id

    called: list[int] = []

    async def refresh(_factory, _cipher, selected_provider_id):
        called.append(selected_provider_id)
        from carlo.model_providers import ModelRefreshResult

        return ModelRefreshResult(selected_provider_id, 2, 1)

    monkeypatch.setattr("carlo.api.refresh_model_provider", refresh, raising=False)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        response = await client.post(
            f"/api/settings/model-providers/{provider_id}/refresh",
            headers={"Origin": "http://test"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "provider_id": provider_id,
        "seen": 2,
        "unavailable": 1,
    }
    assert called == [provider_id]


@pytest.mark.asyncio
async def test_model_provider_delete_refuses_profile_references(settings_app) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        free = ModelProvider(
            name="Free",
            slug="free",
            kind="openai-compatible",
            base_url="http://free.test/v1",
        )
        used = ModelProvider(
            name="Used",
            slug="used",
            kind="openai-compatible",
            base_url="http://used.test/v1",
        )
        model = AvailableModel(
            model_provider=used,
            external_id="used-model",
            status="AVAILABLE",
            discovered_context_window=65_536,
            discovered_max_tokens=16_384,
        )
        profile = AgentProfile(name="implementation", provider="pi")
        session.add_all([free, used, model, profile])
        await session.flush()
        profile.available_model_id = model.id
        await session.commit()
        free_id, used_id = free.id, used.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        assert (
            await client.delete(f"/api/settings/model-providers/{used_id}")
        ).status_code == 409
        assert (
            await client.delete(f"/api/settings/model-providers/{free_id}")
        ).status_code == 204

    async with factory() as session:
        assert await session.get(ModelProvider, free_id) is None
        assert await session.get(ModelProvider, used_id) is not None


@pytest.mark.asyncio
async def test_pi_settings_reject_policy_that_does_not_fit_available_models(
    settings_app,
) -> None:
    app, factory, _ = settings_app
    async with factory() as session:
        provider = ModelProvider(
            name="Small",
            slug="small",
            kind="openai-compatible",
            base_url="http://small.test/v1",
        )
        session.add(
            AvailableModel(
                model_provider=provider,
                external_id="small",
                status="AVAILABLE",
                discovered_context_window=100,
                discovered_max_tokens=10,
            )
        )
        await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        response = await client.patch(
            "/api/settings/pi",
            headers={"Origin": "http://test"},
            json={"reserve_percent": 90, "keep_recent_percent": 20},
        )
        assert response.status_code == 422

        current = await client.get("/api/settings/pi")
        assert current.json()["reserve_percent"] == 10


# --- provider balance route -------------------------------------------------

OPENROUTER_BALANCE_BASE = "https://openrouter.ai/api/v1"


class RecordingBalanceTransport:
    """Records the single request the balance route would make upstream."""

    def __init__(self, response: BalanceHttpResponse):
        self.response = response
        self.calls: list[dict] = []

    async def get(self, url, headers, *, timeout, max_bytes):
        self.calls.append({"url": url, "headers": dict(headers)})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _install_balance_transport(monkeypatch, transport) -> None:
    # Route the API route through the real adapter, with a fake transport.
    from carlo import provider_balance

    real_read = provider_balance.read_provider_balance

    async def fake_read(kind, base_url, credential, **kwargs):
        kwargs["transport"] = transport
        return await real_read(kind, base_url, credential, **kwargs)

    monkeypatch.setattr("carlo.api.read_provider_balance", fake_read)


async def _add_provider(factory, **fields) -> int:
    async with factory() as session:
        provider = ModelProvider(**fields)
        session.add(provider)
        await session.commit()
        return provider.id


@pytest.mark.asyncio
async def test_openrouter_balance_returns_live_remaining_without_secret_leak(
    settings_app, monkeypatch, caplog
) -> None:
    app, factory, key = settings_app
    cipher = CredentialCipher.from_base64(key)
    encrypted = cipher.encrypt("sk-or-secret")
    provider_id = await _add_provider(
        factory,
        name="OpenRouter",
        slug="openrouter",
        kind="openai-compatible",
        base_url=OPENROUTER_BALANCE_BASE,
        credential_ciphertext=encrypted.ciphertext,
        credential_nonce=encrypted.nonce,
    )
    transport = RecordingBalanceTransport(
        BalanceHttpResponse(
            200, b'{"data": {"total_credits": 20, "total_usage": 7.25}}'
        )
    )
    _install_balance_transport(monkeypatch, transport)
    caplog.set_level(logging.DEBUG)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        response = await client.get(
            f"/api/settings/model-providers/{provider_id}/balance"
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body == {
        "status": "available",
        "currency": "USD",
        "total_credits": "20",
        "total_usage": "7.25",
        "remaining": "12.75",
        "checked_at": body["checked_at"],
        "error_code": None,
    }
    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["url"] == "https://openrouter.ai/api/v1/credits"
    assert call["headers"]["Authorization"] == "Bearer sk-or-secret"
    assert "sk-or-secret" not in response.text
    assert "sk-or-secret" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response_body",
    [
        b"{not json",
        b'{"data": {"total_credits": "20", "total_usage": 1}}',
    ],
)
async def test_balance_upstream_error_stays_http_200_with_no_store(
    settings_app, monkeypatch, response_body
) -> None:
    app, factory, key = settings_app
    cipher = CredentialCipher.from_base64(key)
    encrypted = cipher.encrypt("sk-or-secret")
    provider_id = await _add_provider(
        factory,
        name="OpenRouter",
        slug="openrouter",
        kind="openai-compatible",
        base_url=OPENROUTER_BALANCE_BASE,
        credential_ciphertext=encrypted.ciphertext,
        credential_nonce=encrypted.nonce,
    )
    transport = RecordingBalanceTransport(BalanceHttpResponse(200, response_body))
    _install_balance_transport(monkeypatch, transport)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        response = await client.get(
            f"/api/settings/model-providers/{provider_id}/balance"
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["status"] == "error"
    assert body["error_code"] == "invalid_response"
    assert body["remaining"] is None
    assert body["currency"] is None


@pytest.mark.asyncio
async def test_balance_timeout_is_a_safe_error_result(settings_app, monkeypatch) -> None:
    app, factory, key = settings_app
    cipher = CredentialCipher.from_base64(key)
    encrypted = cipher.encrypt("sk-or-secret")
    provider_id = await _add_provider(
        factory,
        name="OpenRouter",
        slug="openrouter",
        kind="openai-compatible",
        base_url=OPENROUTER_BALANCE_BASE,
        credential_ciphertext=encrypted.ciphertext,
        credential_nonce=encrypted.nonce,
    )
    transport = RecordingBalanceTransport(TimeoutError("boom sk-or-secret"))
    _install_balance_transport(monkeypatch, transport)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        response = await client.get(
            f"/api/settings/model-providers/{provider_id}/balance"
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["status"] == "error"
    assert body["error_code"] == "timeout"
    assert "sk-or-secret" not in response.text


@pytest.mark.asyncio
async def test_balance_requires_admin_and_never_calls_transport_before_auth(
    settings_app, monkeypatch
) -> None:
    app, factory, _ = settings_app
    provider_id = await _add_provider(
        factory,
        name="OpenRouter",
        slug="openrouter",
        kind="openai-compatible",
        base_url=OPENROUTER_BALANCE_BASE,
    )
    async with factory() as session:
        session.add(
            User(
                username="member",
                password_hash=hash_password("member-password"),
                role="member",
            )
        )
        await session.commit()
    transport = RecordingBalanceTransport(
        BalanceHttpResponse(200, b'{"data": {"total_credits": 1, "total_usage": 0}}')
    )
    _install_balance_transport(monkeypatch, transport)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        anonymous = await client.get(
            f"/api/settings/model-providers/{provider_id}/balance"
        )
        await client.post(
            "/api/auth/login",
            json={"username": "member", "password": "member-password"},
        )
        forbidden = await client.get(
            f"/api/settings/model-providers/{provider_id}/balance"
        )
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        missing = await client.get("/api/settings/model-providers/999999/balance")

    assert anonymous.status_code == 401
    assert forbidden.status_code == 403
    assert missing.status_code == 404
    assert transport.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,base_url,credential_mode,expected_status,expected_code",
    [
        ("pi-subscription", "https://example.test", "none", "subscription", None),
        ("openai-compatible", "http://local.test/v1", "none", "unsupported", None),
        (
            "openai-compatible",
            "https://openrouter.ai.evil.test/api/v1",
            "none",
            "unsupported",
            None,
        ),
        (
            "openai-compatible",
            OPENROUTER_BALANCE_BASE,
            "none",
            "error",
            "credential_missing",
        ),
        (
            "openai-compatible",
            OPENROUTER_BALANCE_BASE,
            "undecryptable",
            "error",
            "credential_unavailable",
        ),
    ],
)
async def test_balance_safe_states_never_reach_the_transport(
    settings_app, monkeypatch, kind, base_url, credential_mode, expected_status, expected_code
) -> None:
    app, factory, key = settings_app
    fields = {
        "name": "Safe",
        "slug": f"safe-{credential_mode}-{expected_code or expected_status}",
        "kind": kind,
        "base_url": base_url,
    }
    if credential_mode == "undecryptable":
        fields["credential_ciphertext"] = b"\x00" * 32
        fields["credential_nonce"] = os.urandom(12)
    provider_id = await _add_provider(factory, **fields)
    transport = RecordingBalanceTransport(
        BalanceHttpResponse(200, b'{"data": {"total_credits": 1, "total_usage": 0}}')
    )
    _install_balance_transport(monkeypatch, transport)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        response = await client.get(
            f"/api/settings/model-providers/{provider_id}/balance"
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {
        "status",
        "currency",
        "total_credits",
        "total_usage",
        "remaining",
        "checked_at",
        "error_code",
    }
    assert body["status"] == expected_status
    assert body["error_code"] == expected_code
    assert transport.calls == []


@pytest.mark.asyncio
async def test_balance_does_not_change_provider_listing_payload(
    settings_app, monkeypatch
) -> None:
    app, factory, key = settings_app
    cipher = CredentialCipher.from_base64(key)
    encrypted = cipher.encrypt("sk-or-secret")
    provider_id = await _add_provider(
        factory,
        name="OpenRouter",
        slug="openrouter",
        kind="openai-compatible",
        base_url=OPENROUTER_BALANCE_BASE,
        credential_ciphertext=encrypted.ciphertext,
        credential_nonce=encrypted.nonce,
    )
    transport = RecordingBalanceTransport(
        BalanceHttpResponse(
            200, b'{"data": {"total_credits": 20, "total_usage": 7.25}}'
        )
    )
    _install_balance_transport(monkeypatch, transport)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        before = await client.get("/api/settings/model-providers")
        balance = await client.get(
            f"/api/settings/model-providers/{provider_id}/balance"
        )
        after = await client.get("/api/settings/model-providers")

    assert balance.status_code == 200
    assert after.status_code == 200
    assert after.json() == before.json()
    assert "balance" not in before.json()[0]
    assert "sk-or-secret" not in after.text
