import asyncio
import base64
import shutil
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from carlo.action_runner import ActionExecutor, ActionOrchestrator
from carlo.admin import bootstrap_admin
from carlo.api import create_app
from carlo.config import Settings
from carlo.domain import TaskStage, TaskStatus
from carlo.model_providers import CredentialCipher
from carlo.models import AgentProfile, Discovery, PipelineResource, PlanRevision, Task
from carlo.orchestrator import Orchestrator
from carlo.pipeline_runner import PipelineRunner, PipelineError, check_manifests
from carlo.resources import validate_config
from tests.fakes import FakeProvider, delivery_contract
from tests.test_action_runner import database
from tests.test_actions import git, repository


def kubeconfig():
    return {
        "apiVersion": "v1", "kind": "Config", "current-context": "c",
        "contexts": [{"name": "c", "context": {"cluster": "c", "user": "u"}}],
        "clusters": [{"name": "c", "cluster": {"server": "https://example.invalid"}}],
        "users": [{"name": "u", "user": {"token": "private-token"}}],
    }


def test_kubeconfig_rejects_external_credentials():
    for key in ("exec", "client-key", "tokenFile", "auth-provider"):
        value = kubeconfig()
        value["users"][0]["user"][key] = "/tmp/local"
        with pytest.raises(HTTPException):
            validate_config(json.dumps(value))


def test_chart_must_use_authorized_namespace_and_digest():
    spec = {"namespace": "demo-test", "release": "demo", "image": "example@sha256:" + "1" * 64}
    with pytest.raises(PipelineError, match="namespace"):
        check_manifests("kind: Service\nmetadata: {namespace: demo}", spec)
    with pytest.raises(PipelineError, match="digest"):
        check_manifests("kind: Deployment\nmetadata: {name: demo}\n"
                        "spec: {template: {spec: {containers: [{image: example:latest}]}}}", spec)


@pytest.fixture
async def setup(tmp_path):
    repo = repository(tmp_path, "version: 1\nactions: {}\n")
    (repo / "Makefile").write_text("test:\n\t@echo tested\n")
    shutil.copytree(Path(__file__).parents[2] / "docs/examples/helm", repo / "deploy/helm")
    (repo / ".github/workflows").mkdir(parents=True)
    (repo / ".github/workflows/tests.yml").write_text("on: push\njobs: {}\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "pipeline")
    git(repo, "branch", "carlo-Dev")
    engine, factory = await database()
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE pipeline_resources RESTART IDENTITY"))
    await bootstrap_admin(factory, "admin", "admin-password")
    key = base64.b64encode(b"a" * 32).decode()
    root = tmp_path / "artifacts"
    app = create_app(factory, FakeProvider("{}"), Settings(
        app_origin="http://test", artifact_root=str(root), credential_encryption_key=key,
    ))
    executor = ActionExecutor(factory, root, cipher=CredentialCipher.from_base64(key))
    worker = ActionOrchestrator(engine, factory, executor.run)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        p = await client.post("/api/projects", json={"key": "DM", "name": "Demo", "repository_path": str(repo)})
        assert p.status_code == 201
        for data in [
            dict(name="kube", kind="kubernetes", value=json.dumps(kubeconfig()), is_default=True),
            dict(name="zot", kind="registry", endpoint="zot.example.org", username="ci", value="protected", is_default=True),
            dict(name="TOKEN", kind="secret", value="private-token"),
        ]:
            r = await client.post("/api/pipeline-resources", json=data)
            assert r.status_code == 201 and data["value"] not in r.text, r.text
        yield client, worker, factory, repo, root
    await engine.dispose()


BASE = "/api/projects/1/pipeline"


async def queue(client, **request):
    if not request:
        request["environment"] = "test"
    response = await client.post(BASE + "/preview", json=request)
    assert response.status_code == 200, response.text
    result = await client.post(BASE + "/runs", json={**request, "token": response.json()["token"]})
    assert result.status_code == 201, result.text
    return result.json()


async def test_release_and_manual_promotion(setup, monkeypatch):
    client, worker, factory, repo, root = setup
    calls = []
    real = PipelineRunner.command
    digest = "sha256:" + "1" * 64
    image = "zot.example.org/demo@" + digest

    async def command(self, *args, **kwargs):
        calls.append(args)
        if args[0] in ("git", "make"):
            return await real(self, *args, **kwargs)
        if "create" in args:
            assert json.loads(kwargs["stdin"])["kind"] == "Job"
        if args[-2:] == ("cat", "/tmp/result.json"):
            return json.dumps({"containerimage.digest": digest})
        if args[:2] == ("helm", "template") and shutil.which("helm"):
            return await real(self, *args, **kwargs)
        if "get" in args or "template" in args:
            return json.dumps({"kind": "Deployment", "metadata": {"name": "demo"},
                               "spec": {"template": {"spec": {"containers": [{"image": image}]}}}})
        return ""

    monkeypatch.setattr(PipelineRunner, "command", command)
    sha = git(repo, "rev-parse", "HEAD")
    async with factory() as session:
        task = Task(id="DM-1", project_id=1, title="Launch", goal="test", sequence=1,
                    stage=TaskStage.AWAITING_APPROVAL, checkpoint_sha=sha, branch_name="main")
        plan = PlanRevision(task=task, revision=1, brief_markdown="B", plan_markdown="P",
                            metadata_json={"delivery": delivery_contract("make test"), "validation_commands": ["make test"]})
        session.add_all([task, plan])
        await session.commit()
    result = await client.post("/api/tasks/DM-1/approve", json={"version": 1, "revision": 1, "deploy_test": True})
    assert result.status_code == 200, result.text
    assert (await client.get("/api/action-runs")).json() == []
    async with factory() as session:
        task = await session.get(Task, "DM-1")
        task.status = TaskStatus.IN_PROGRESS
        task.stage = TaskStage.VALIDATING
        await session.commit()
    orchestrator = Orchestrator(worker.engine, factory, None, root)
    await orchestrator._finish("DM-1", "validated")
    await orchestrator._finish("DM-1", "validated")
    assert len((await client.get("/api/action-runs")).json()) == 1
    assert (await client.post(BASE + "/preview", json={"source": 1})).status_code == 409
    await worker.run_next()
    run = (await client.get("/api/action-runs/1")).json()
    assert run["status"] == "succeeded", run["recent_output"]
    assert run["definition"]["pipeline"]["image"] == image
    assert calls[0] == ("make", "test")
    assert any("demo-test" in args and "image=" + image in args for args in calls)
    git(repo, "commit", "--allow-empty", "-m", "newer")
    calls.clear()
    preview = (await client.post(BASE + "/preview", json={"source": 1})).json()
    assert (await client.post(BASE + "/runs", json={"source": 1, "token": preview["token"]})).status_code == 409
    prod = await queue(client, source=1, confirm_production=True)
    assert prod["commit_sha"] == sha
    await worker.run_next()
    assert not any("buildctl-daemonless.sh" in args for args in calls)
    assert any("image=" + image in args and "demo" in args and "demo-test" not in args for args in calls)
    assert (await client.get("/api/action-runs/2")).json()["status"] == "succeeded"


async def test_failure_is_reviewed_and_resources_are_pinned(setup):
    client, worker, factory, repo, _ = setup
    async with factory() as session:
        item = await session.get(PipelineResource, 3)
        assert b"private-token" not in item.ciphertext
        session.add(AgentProfile(name="plan"))
        await session.commit()
    (repo / "Makefile").write_text("test:\n\t@echo private-token\n\t@exit 1\n")
    git(repo, "commit", "-am", "failure")
    await queue(client)
    await worker.run_next()
    run = (await client.get("/api/action-runs/1")).json()
    assert [s["status"] for s in run["steps"]] == ["failed", "skipped", "skipped", "skipped"]
    assert "private-token" not in str(run)
    async with factory() as session:
        review = await session.get(Discovery, run["definition"]["pipeline"]["review_id"])
        assert "private-token" not in review.messages[0].content
    await queue(client)
    assert (await client.put(BASE, json={"test_namespace": "another"})).status_code == 200
    await worker.run_next()
    run = (await client.get("/api/action-runs/2")).json()
    assert "settings changed" in run["recent_output"]
    assert (await client.post(BASE + "/preview", json={"source": 2})).status_code == 409


async def test_workflows_receive_selected_inputs_only(setup, monkeypatch):
    client, worker, _, _, _ = setup
    assert (await client.get("/api/projects/1/actions")).json()["workflows"] == [".github/workflows/tests.yml"]
    assert (await client.put(BASE, json={"inputs": [1]})).status_code == 409
    assert (await client.put(BASE, json={"inputs": [3]})).status_code == 200
    assert (await client.delete("/api/pipeline-resources/3")).status_code == 409
    assert (await client.post(BASE + "/preview", json={"workflow": "../file"})).status_code == 409

    async def fake(self, *args, **kwargs):
        secrets = Path(args[args.index("--secret-file") + 1]).read_text()
        assert "private-token" in secrets and "protected" not in secrets
        await self.act_output('{"job":"T","step":"A","stepResult":"success","msg":"private-token"}\n'
                              '{"job":"T","jobResult":"success"}')

    monkeypatch.setattr(PipelineRunner, "command", fake)
    await queue(client, workflow=".github/workflows/tests.yml")
    await worker.run_next()
    result = await client.get("/api/action-runs/1")
    assert "private-token" not in result.text
    assert result.json()["definition"]["pipeline"]["jobs"][0]["result"] == "success"


async def test_resource_overrides_and_credential_rotation(setup):
    client, _, _, _, _ = setup
    data = {"kind": "kubernetes", "name": "other", "value": json.dumps(kubeconfig())}
    other = (await client.post("/api/pipeline-resources", json=data)).json()
    assert (await client.put(BASE, json={"build": other["id"]})).status_code == 200
    preview = (await client.post(BASE + "/preview", json={"environment": "test"})).json()
    refs = preview["pipeline"]["resources"]
    assert refs["build"]["name"] == "other" and refs["test"]["name"] == "kube"
    assert (await client.put("/api/pipeline-resources/2", json={
        "name": "zot", "kind": "registry", "endpoint": "other.org", "username": "ci",
    })).status_code == 422
    response = await client.put("/api/pipeline-resources/4", json={**data, "is_default": True})
    assert response.status_code == 200
    inventory = (await client.get("/api/pipeline-resources")).json()
    assert [r["name"] for r in inventory if r["is_default"] and r["kind"] == "kubernetes"] == ["other"]
    assert "private-token" not in str(inventory)
    assert (await client.post(BASE + "/runs", json={
        "environment": "test", "token": preview["token"],
    })).status_code == 409


async def test_no_production_by_default(setup):
    client, _, _, _, _ = setup
    assert (await client.post(BASE + "/preview", json={})).status_code == 409
    assert (await client.post(BASE + "/preview", json={"environment": "prd"})).status_code == 422
    assert (await client.put(BASE, json={"test_namespace": "demo"})).status_code == 422


async def test_disabled_deployment_blocks_preview_and_queued_release(setup):
    client, worker, _, _, _ = setup
    run = await queue(client)
    disabled = {"standards": {"deployment": "disabled"}}
    assert (await client.put(BASE, json=disabled)).status_code == 200
    assert (await client.post(BASE + "/preview", json={"environment": "test"})).status_code == 409
    await worker.run_next()
    result = (await client.get(f"/api/action-runs/{run['id']}")).json()
    assert result["status"] == "failed"
    assert "Deployment is disabled" in result["recent_output"]


def test_resource_migration_round_trip():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, inspect
    engine = create_engine("postgresql+psycopg:///carlo_test")
    migration = ScriptDirectory(str(Path(__file__).parents[1] / "alembic")).get_revision("f9a21cb330ae").module
    with engine.connect() as conn:
        conn.execute(text("CREATE SCHEMA pipeline_migration_test"))
        conn.execute(text("SET LOCAL search_path TO pipeline_migration_test"))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            assert inspect(conn).has_table("pipeline_resources", schema="pipeline_migration_test")
            migration.downgrade()
            assert not inspect(conn).has_table("pipeline_resources", schema="pipeline_migration_test")
        conn.rollback()
    engine.dispose()


async def test_cancel_during_build_deletes_job_and_skips_deploy(setup, monkeypatch):
    client, worker, _, _, _ = setup
    calls = []
    real = PipelineRunner.command

    async def command(self, *args, **kwargs):
        calls.append(args)
        if args[0] in ("git", "make"):
            return await real(self, *args, **kwargs)
        if "buildctl-daemonless.sh" in args:
            await client.post("/api/action-runs/1/cancel")
            await asyncio.sleep(10)
        return ""

    monkeypatch.setattr(PipelineRunner, "command", command)
    await queue(client)
    await worker.run_next()
    result = (await client.get("/api/action-runs/1")).json()
    assert result["status"] == "cancelled"
    assert "delete" in calls[-1]
    assert [s["status"] for s in result["steps"]] == ["succeeded", "cancelled", "skipped", "skipped"]


async def test_binary_secret_file_and_invalid_inputs(setup, monkeypatch):
    client, worker, _, _, _ = setup
    payload = {"name": "SIGN_KEY", "kind": "file", "encoded": True,
               "value": base64.b64encode(b"binary-secret\x00\xff").decode()}
    invalid = await client.post("/api/pipeline-resources", json={**payload, "name": ""})
    assert invalid.status_code == 422 and payload["value"] not in invalid.text
    result = await client.post("/api/pipeline-resources", json=payload)
    assert result.status_code == 201 and payload["value"] not in result.text
    await client.put(BASE, json={"inputs": [result.json()["id"]]})
    paths = []

    async def command(self, *args, **kwargs):
        path = self.folder / "files/SIGN_KEY"
        paths.append(path)
        assert path.read_bytes() == b"binary-secret\x00\xff"
        assert "--container-options" in args
        await self.act_output('{"job":"T","jobResult":"success"}')

    monkeypatch.setattr(PipelineRunner, "command", command)
    await queue(client, workflow=".github/workflows/tests.yml")
    await worker.run_next()
    assert len(paths) == 1 and not paths[0].exists()
    assert (await client.get("/api/action-runs/1")).json()["status"] == "succeeded"


async def test_probes_use_saved_credentials_and_report_permissions(setup, monkeypatch):
    client, _, _, _, _ = setup

    def registry(item, value):
        assert item.properties["endpoint"] == "zot.example.org"
        return value == "protected"

    class Probe:
        def __init__(self, allowed):
            self.allowed = allowed

        async def communicate(self):
            return (b"yes\n" if self.allowed else b"no\n"), b""

    paths = []

    async def kubectl(*args, **kwargs):
        config = Path(args[2])
        paths.append(config)
        assert args[0] == "kubectl" and "demo-test" in args
        assert json.loads(config.read_text()) == kubeconfig()
        return Probe(args[-1] == "jobs.batch")

    monkeypatch.setattr("carlo.resources.check_registry", registry)
    monkeypatch.setattr("carlo.resources.asyncio.create_subprocess_exec", kubectl)
    assert (await client.post("/api/pipeline-resources/2/test")).json() == {"ok": True}
    result = await client.post("/api/pipeline-resources/1/test?namespace=demo-test")
    assert result.json() == {"ok": True, "build": True, "deploy": False}
    assert len(paths) == 2 and not paths[0].exists()
