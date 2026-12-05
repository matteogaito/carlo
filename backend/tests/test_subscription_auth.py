import asyncio
import json
import sys
import os
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from carlo.api import create_app
from carlo.config import Settings
from carlo.models import AgentProfile, ModelProvider, AvailableModel
from carlo.model_providers import resolve_agent_profile
from carlo.subscription_auth import SubscriptionAuth, KIND, SubscriptionAuthError, pi_package_root, HELPER
from carlo.pi_runtime import PiRuntimeSnapshotBuilder
from tests.fakes import FakeProvider
from tests.test_model_provider_api import settings_app
from tests.test_pi_runtime import profile_model


CATALOG = {"type": "connected", "data": [{
    "id": "test-codex", "name": "Test Codex", "context_window": 262144,
    "max_tokens": 65536, "input": ["text", "image"], "reasoning": True,
}]}


def test_installed_pi_reuses_subscription_credentials_without_network_or_api_fallback(tmp_path, profile_model):
    if not shutil.which("pi") or not shutil.which("node"):
        pytest.skip("Pi/Node not installed")
    root = pi_package_root("pi")
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    store = directory / "auth.json"
    store.write_text(json.dumps({"openai-codex": {
        "type": "oauth", "access": "offline-test-access", "refresh": "offline-test-refresh",
        "expires": int((time.time() + 3600) * 1000), "accountId": "offline-account",
    }}))
    store.chmod(0o600)
    model = replace(profile_model, provider_slug="openai-codex", api="openai-codex-responses",
                    api_key=None, billing_mode="subscription", auth_connection="connection-1",
                    credential_path=str(store))
    runtime = PiRuntimeSnapshotBuilder(tmp_path / "runtime").materialize("offline-job", model)
    script = f"""
import assert from 'node:assert/strict';
globalThis.fetch = () => {{ throw new Error('Unexpected network request'); }};
const {{ ModelRuntime }} = await import({json.dumps((root / 'dist/core/model-runtime.js').as_uri())});
const runtime = await ModelRuntime.create({{authPath: {json.dumps(str(runtime.agent_dir / 'auth.json'))},
    modelsPath: {json.dumps(str(runtime.agent_dir / 'models.json'))},
    modelsStorePath: {json.dumps(str(directory / 'models-cache.json'))}}});
assert.equal(runtime.isUsingSubscription('openai-codex'), true);
assert.equal((await runtime.getAuth('openai-codex')).auth.apiKey, 'offline-test-access');
process.argv = [process.execPath, {json.dumps(str(HELPER))}, {json.dumps(str(root))}, 'catalog', {json.dumps(str(directory))}];
await import({json.dumps(HELPER.as_uri())});
"""
    result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script],
                            capture_output=True, text=True, timeout=30,
                            env={"PATH": os.environ["PATH"], "HOME": str(tmp_path),
                                 "PI_CODING_AGENT_DIR": str(directory), "PI_OFFLINE": "1"})
    assert result.returncode == 0, result.stderr
    catalog = json.loads(result.stdout)
    assert catalog["type"] == "connected" and catalog["data"]
    assert all(model["context_window"] and model["max_tokens"] for model in catalog["data"])
    assert "offline-test-access" not in result.stdout


def test_installed_pi_device_flow_exposes_only_the_code_and_catalog(tmp_path):
    if not shutil.which("pi") or not shutil.which("node"):
        pytest.skip("Pi/Node not installed")
    root = pi_package_root("pi")
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    script = f"""
import assert from 'node:assert/strict';
const access = ['header', Buffer.from(JSON.stringify({{'https://api.openai.com/auth':{{chatgpt_account_id:'offline-account'}}}})).toString('base64'), 'signature'].join('.');
globalThis.fetch = async (url, options) => {{
  assert.equal(options.method, 'POST');
  if (String(url).endsWith('/deviceauth/usercode')) return Response.json({{device_auth_id:'offline-device', user_code:'TEST-CODE', interval:'0'}});
  if (String(url).endsWith('/deviceauth/token')) return Response.json({{authorization_code:'offline-code', code_verifier:'offline-verifier'}});
  if (String(url).endsWith('/oauth/token')) {{
    assert.equal(new URLSearchParams(options.body).get('redirect_uri'), 'https://auth.openai.com/deviceauth/callback');
    return Response.json({{access_token:access, refresh_token:'offline-test-refresh', expires_in:3600}});
  }}
  throw new Error('Unexpected request');
}};
process.argv = [process.execPath, {json.dumps(str(HELPER))}, {json.dumps(str(root))}, 'login', {json.dumps(str(directory))}];
await import({json.dumps(HELPER.as_uri())});
"""
    # Keep the parent pipe open, just as CARLO does; EOF intentionally cancels Pi login.
    with subprocess.Popen([shutil.which("node"), "--input-type=module", "-e", script],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          env={"PATH": os.environ["PATH"], "HOME": str(tmp_path),
                               "PI_CODING_AGENT_DIR": str(directory), "PI_OFFLINE": "1"}) as process:
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
        output, error = process.stdout.read(), process.stderr.read()
        assert process.returncode == 0, error
    events = [json.loads(line) for line in output.splitlines()]
    assert events[0] == {"type": "device_code", "user_code": "TEST-CODE",
                         "verification_uri": "https://auth.openai.com/codex/device", "expires_in": 900}
    assert events[-1]["type"] == "connected" and events[-1]["data"]
    stored = json.loads((directory / "auth.json").read_text())["openai-codex"]
    assert stored["type"] == "oauth" and stored["refresh"] == "offline-test-refresh"
    assert stored["access"] not in output and stored["refresh"] not in output
    assert (directory / "auth.json").stat().st_mode & 0o077 == 0


def test_subscription_runtime_shares_pi_credential_lock_and_never_uses_an_api_key(tmp_path, profile_model):
    store = tmp_path / "private" / "auth.json"
    store.parent.mkdir(mode=0o700)
    store.write_text('{"openai-codex":{"type":"oauth","access":"test-secret"}}')
    store.chmod(0o600)
    model = replace(profile_model, provider_slug="openai-codex", api="openai-codex-responses",
                    api_key=None, billing_mode="subscription", auth_connection="connection-1",
                    credential_path=str(store))
    builder = PiRuntimeSnapshotBuilder(tmp_path / "runtime")
    first = builder.materialize("job-1", model)
    second = builder.materialize("job-2", model)
    assert (first.agent_dir / "auth.json").resolve() == (second.agent_dir / "auth.json").resolve() == store
    assert "CARLO_PI_MODEL_API_KEY" not in first.environment
    assert "apiKey" not in json.loads((first.agent_dir / "models.json").read_text())["providers"]["openai-codex"]
    assert "test-secret" not in (first.agent_dir / "manifest.json").read_text()
    other_store = store.parent / "other.json"
    other_store.write_text("{}")
    other_store.chmod(0o600)
    with pytest.raises(ValueError, match="account changed"):
        builder.materialize("job-1", replace(model, credential_path=str(other_store)))
    store.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        builder.materialize("job-3", model)


@pytest.mark.asyncio
async def test_device_login_stays_on_server_and_is_owned_by_the_admin(settings_app, tmp_path, monkeypatch):
    _, factory, _ = settings_app
    app = create_app(factory, FakeProvider("{}"), Settings(app_origin="http://test", artifact_root=str(tmp_path)))
    manager = app.state.subscription_auth
    processes = []

    async def fake_start(executable, action, directory):
        if action == "logout":
            (directory / "auth.json").write_text("{}")
            return await asyncio.create_subprocess_exec(
                sys.executable, "-c", 'print(\'{"type":"disconnected"}\')',
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            )
        script = """
import json,sys,time
from pathlib import Path
print(json.dumps({'type':'device_code','user_code':'ABCD-EFGH','verification_uri':'https://auth.openai.com/codex/device'}),flush=True)
time.sleep(.1)
Path(sys.argv[1], 'auth.json').write_text('{"openai-codex":{"type":"oauth","access":"test-secret"}}')
print(sys.argv[2],flush=True)
"""
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "-c", script, str(directory), json.dumps(CATALOG),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        processes.append(process)
        return process

    monkeypatch.setattr("carlo.subscription_auth.pi_package_root", lambda _: tmp_path)
    monkeypatch.setattr("carlo.subscription_auth.start_helper", fake_start)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/api/settings/chatgpt/login")).status_code == 401
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        assert (await client.post("/api/settings/chatgpt/login")).status_code == 403
        client.headers["Origin"] = "http://test"
        started = await client.post("/api/settings/chatgpt/login")
        assert started.status_code == 200
        login_id = started.json()["id"]
        assert (await client.get("/api/settings/chatgpt/login/wrong")).status_code == 404
        with pytest.raises(SubscriptionAuthError):
            manager.get(login_id, manager.pending.owner + 1)
        await asyncio.wait_for(manager.pending.task, 5)
        result = await client.get(f"/api/settings/chatgpt/login/{login_id}")
        assert result.json()["status"] == "connected"
        assert "test-secret" not in result.text
        providers = (await client.get("/api/settings/model-providers")).json()
        provider = providers[0]
        assert provider["kind"] == KIND
        assert provider["credential_configured"] is True
        assert "directory" not in json.dumps(provider)
        assert "test-secret" not in json.dumps(provider)
        models = (await client.get("/api/settings/models")).json()
        assert models[0]["effective_max_tokens"] == 65536
        assert (await client.patch(f'/api/settings/model-providers/{provider["id"]}', json={"api_key":"wrong"})).status_code == 422
    async with factory() as session:
        profile = AgentProfile(name="advisor", provider="pi", available_model_id=models[0]["id"], permissions={}, context_policy={})
        session.add(profile)
        await session.flush()
        resolved = await resolve_agent_profile(session, profile, None)
        assert resolved.resolved_model.billing_mode == "subscription"
        assert resolved.resolved_model.api_key is None
        assert resolved.resolved_model.api == "openai-codex-responses"
        assert resolved.resolved_model.credential_path.endswith("/auth.json")
        assert resolved.resolved_model.pricing is None
    assert all(process.returncode == 0 for process in processes)
    assert manager.pending.directory.stat().st_mode & 0o077 == 0
    assert (manager.pending.directory / "auth.json").stat().st_mode & 0o077 == 0
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        assert (await client.delete("/api/settings/chatgpt")).status_code == 204
        assert (await client.get("/api/settings/chatgpt")).json()["connected"] is False
    assert json.loads((manager.pending.directory / "auth.json").read_text()) == {}


@pytest.mark.asyncio
async def test_cancel_stops_silent_pi_login_and_discards_only_its_store(settings_app, tmp_path, monkeypatch):
    manager = SubscriptionAuth(settings_app[1], Settings(artifact_root=str(tmp_path)))
    monkeypatch.setattr("carlo.subscription_auth.pi_package_root", lambda _: tmp_path)
    processes = []

    async def fake_start(*args):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import time; time.sleep(60)",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        processes.append(process)
        return process

    monkeypatch.setattr("carlo.subscription_auth.start_helper", fake_start)
    first = await manager.start(1)
    assert (await manager.start(1))["id"] == first["id"]
    with pytest.raises(SubscriptionAuthError):
        await manager.start(2)
    while not processes:
        await asyncio.sleep(.01)
    directory = manager.pending.directory
    await manager.cancel(first["id"], 1)
    assert manager.pending.status == "cancelled"
    assert processes[0].returncode is not None
    assert not directory.exists()
