import asyncio
import json
import logging
import os
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from carlo.pi_runtime import PiRuntimeSnapshotBuilder
from carlo.provider import (
    AgentProfile,
    ContextLimitError,
    OutputLimitError,
    PiProvider,
    PROJECT_DELIVERY_PROMPT,
    ProviderError,
    ResolvedModel,
    ResolvedPiPackage,
)


@pytest.mark.asyncio
async def test_profile_budget_keeps_usage_and_records_failed_job(tmp_path: Path):
    executable = tmp_path / "pi"
    executable.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps({'type':'message_end','message':{'role':'assistant','responseId':'cost-1','usage':{'input':1000,'output':1000},'content':[{'type':'text','text':'done'}],'stopReason':'stop'}}))\n")
    executable.chmod(0o755)
    profile = AgentProfile("advisor", None, "high", ("read",), (),
        replace(_resolved_model(), pricing={"input":2,"output":10,"cacheRead":0,"cacheWrite":0}),
        execution_policy={"max_cost_usd":"0.001"})
    seen = []
    async def collect(event): seen.append(event)
    provider = PiProvider(str(executable), tmp_path / "sessions", runtime_builder=PiRuntimeSnapshotBuilder(tmp_path / "runtime"))
    with pytest.raises(ProviderError, match="cost budget"):
        await provider.run(profile, "Diagnose", str(tmp_path), "job-one", on_event=collect)
    assert any(event["type"] == "model.usage" for event in seen)
    assert seen[-1]["type"] == "agent.execution_failed"
    assert seen[-1]["payload"]["profile"] == "advisor"
    assert seen[-1]["payload"]["model_calls"] == 1
    assert seen[-1]["payload"]["cost_usd"] == "0.012"
    assert seen[0]["payload"]["configuration"]["effort"] == "high"


def test_managed_profile_requires_snapshot_and_explicit_empty_tools_disable_tools(tmp_path: Path):
    provider = PiProvider("pi", tmp_path)
    profile = AgentProfile("advisor", None, "high", (), (), _resolved_model(), permissions={"tools": []})
    with pytest.raises(ProviderError, match="snapshot"):
        provider._runtime(profile, "job", str(tmp_path))
    assert "--no-tools" in provider._profile_arguments(profile)
    provider.runtime_builder = PiRuntimeSnapshotBuilder(tmp_path / "runtime")
    with pytest.raises(ProviderError, match="resolved execution configuration"):
        provider._runtime(AgentProfile("advisor", None, None, (), ()), "job", str(tmp_path))


@pytest.mark.asyncio
async def test_unknown_cost_budget_prevents_launch(tmp_path: Path):
    profile = AgentProfile("advisor", None, None, (), (), _resolved_model(), execution_policy={"max_cost_usd": "1"})
    seen = []
    async def collect(event): seen.append(event)
    provider = PiProvider("/no-such-pi", tmp_path, runtime_builder=PiRuntimeSnapshotBuilder(tmp_path / "runtime"))
    with pytest.raises(ProviderError, match="requires known model rates"):
        await provider.run(profile, "Work", str(tmp_path), "unknown-budget", collect)
    assert not (tmp_path / "runtime").exists()
    assert seen[-1]["type"] == "agent.execution_failed"


@pytest.mark.asyncio
async def test_delivery_policy_is_loaded_and_cannot_change_inside_an_existing_session(tmp_path, monkeypatch):
    import carlo.provider as module

    policy = tmp_path / "delivery-policy.md"
    policy.write_text("Read DELIVERY.md before planning an artifact.")
    monkeypatch.setattr(module, "PROJECT_DELIVERY_PROMPT", policy)
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\nimport json, sys\n"
        "policy = sys.argv[sys.argv.index('--append-system-prompt') + 1]\n"
        "print(json.dumps({'type': 'final', 'output': policy}))\n"
    )
    executable.chmod(0o755)
    profile = AgentProfile("plan", None, None, ("read",), (), _resolved_model())
    provider = PiProvider(str(executable), tmp_path / "sessions",
                          runtime_builder=PiRuntimeSnapshotBuilder(tmp_path / "runtime"))
    result = await provider.run(profile, "Plan delivery", str(tmp_path), "delivery-session")
    assert result.output == policy.read_text()
    manifest = json.loads((tmp_path / "runtime/delivery-session/manifest.json").read_text())
    assert manifest["configuration"]["project_delivery_policy"] == policy.read_text()
    policy.write_text("A changed policy must require a new session.")
    with pytest.raises(ProviderError, match="execution profile changed"):
        await provider.run(profile, "Continue delivery", str(tmp_path), "delivery-session")
    fresh = await provider.run(profile, "Plan delivery", str(tmp_path), "new-delivery-session")
    assert fresh.output == policy.read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("extension_blocks", [False, True])
async def test_rpc_profile_tool_cap_aborts_and_records_failure(tmp_path: Path, extension_blocks: bool):
    executable = tmp_path / "rpc-pi"
    script = "#!/usr/bin/env python3\nimport json,sys\nfor line in sys.stdin:\n c=json.loads(line)\n print(json.dumps({'type':'response','id':c['id'],'command':c['type'],'success':True}),flush=True)\n if c['type']=='prompt':\n"
    script += "  print('CARLO_TOOL_BUDGET_EXCEEDED',file=sys.stderr,flush=True)\n" if extension_blocks else "  for i in range(2): print(json.dumps({'type':'tool_execution_start','toolName':'read'}),flush=True)\n"
    executable.write_text(script + "  print(json.dumps({'type':'agent_end'}),flush=True)\n")
    executable.chmod(0o755)
    profile = AgentProfile("advisor", "test/model", None, ("read",), (), execution_policy={"max_tool_calls":1})
    provider = PiProvider(str(executable), tmp_path / "sessions")
    session = await provider.open_conversation(profile, str(tmp_path), "rpc-tools")
    events = []
    try:
        with pytest.raises(ProviderError, match="tool-call budget"):
            async for event in session.prompt("Work"):
                events.append(event)
        assert events[-1].type == "agent.execution_failed"
        assert events[-1].payload["profile"] == "advisor"
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_rpc_idle_timeout_still_propagates_and_retains_failure_metadata(tmp_path: Path):
    from carlo.provider import PiRpcSession
    from types import MethodType
    session = object.__new__(PiRpcSession)
    session.profile = AgentProfile("advisor", "test/model", None, (), ())
    session.session_id = "idle-job"
    async def idle(self, message, *, images=()):
        await asyncio.sleep(10)
        yield None
    session._prompt = MethodType(idle, session)
    events = session.prompt("Work")
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(anext(events), .01)
    assert session.last_job_event["type"] == "agent.execution_failed"
    assert session.last_job_event["payload"]["error_type"] == "CancelledError"


@pytest.mark.asyncio
async def test_rpc_provider_error_preserves_output_and_records_failure():
    from carlo.provider import PiRpcSession, ConversationEvent
    session = object.__new__(PiRpcSession)
    session.profile = AgentProfile("advisor", "test/model", None, (), ())
    session.session_id, session.configuration, session._stderr = "rpc-error", None, b""
    session._events = asyncio.Queue()
    session._events.put_nowait(ConversationEvent("message_end", {"message": {
        "role": "assistant", "stopReason": "error", "errorMessage": "provider rejected request", "content": [],
    }}))
    session._events.put_nowait(ConversationEvent("agent_end", {}))
    async def command(*args, **kwargs): return {}
    session._command = command
    seen = []
    with pytest.raises(ProviderError, match="provider rejected request"):
        async for event in session.prompt("Work"):
            seen.append(event)
    assert any(event.type == "message_end" for event in seen)
    assert seen[-1].type == "agent.execution_failed"


def _resolved_model() -> ResolvedModel:
    return ResolvedModel(
        model_provider_id=1,
        available_model_id=2,
        provider_slug="omlx",
        base_url="http://127.0.0.1:11435/v1",
        api="openai-completions",
        external_id="qwen",
        display_name="Qwen",
        api_key="secret-local-key",
        compatibility={},
        input_modalities=("text",),
        reasoning=True,
        context_window=65_536,
        max_tokens=16_384,
        compaction_enabled=True,
        reserve_tokens=16_384,
        keep_recent_tokens=13_107,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["implementation", "complete"])
async def test_manual_pi_uses_managed_runtime_on_the_chosen_checkout(tmp_path, monkeypatch, role):
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\n"
        "from pathlib import Path\n"
        "Path('launch.json').write_text(json.dumps({"
        "'args': sys.argv[1:], 'agent_dir': os.environ['PI_CODING_AGENT_DIR'], "
        "'tool_cap': os.environ['CARLO_MAX_TOOL_CALLS'], "
        "'model_key': os.environ['CARLO_PI_MODEL_API_KEY'] == 'secret-local-key', "
        "'has_database_url': 'CARLO_DATABASE_URL' in os.environ}))\n"
    )
    executable.chmod(0o755)
    monkeypatch.setenv("CARLO_DATABASE_URL", "private-configuration")
    checkout = tmp_path / "project"
    checkout.mkdir()
    package_dir = tmp_path / "sandbox"
    package_dir.mkdir()
    package = ResolvedPiPackage(1, "npm:pi-sandbox", "npm:pi-sandbox", "1.0", str(package_dir), {})
    monkeypatch.setattr(PiProvider, "_require_sandbox_rg", lambda *_: None)
    profile = AgentProfile(
        role, None, "high", ("read", "bash"), ("carlo-runtime",), _resolved_model(),
        packages=(package,), execution_policy={"max_tool_calls": 42},
    )
    sessions = tmp_path / "pi-manual-sessions"
    provider = PiProvider(str(executable), sessions, runtime_builder=PiRuntimeSnapshotBuilder(tmp_path / "pi-runtime"))

    assert await provider.run_interactive(profile, str(checkout)) == 0
    launch = json.loads((checkout / "launch.json").read_text())
    arguments = launch["args"]
    assert "--mode" not in arguments and "--print" not in arguments
    assert arguments[arguments.index("--session-dir") + 1] == str(sessions)
    assert arguments[arguments.index("--model") + 1] == "omlx/qwen"
    assert arguments[arguments.index("--thinking") + 1] == "high"
    assert arguments[arguments.index("--tools") + 1] == "read,bash"
    assert Path(arguments[arguments.index("--skill") + 1]).name == "carlo-runtime"
    assert arguments[arguments.index("-e") + 1] == str(package_dir)
    assert Path(arguments[arguments.index("--extension") + 1]).name == "carlo-execution-guard.mjs"
    assert launch["tool_cap"] == "42" and launch["model_key"] and not launch["has_database_url"]
    runtime = Path(launch["agent_dir"])
    assert runtime.name.startswith("manual-") and (runtime / "sandbox.json").is_file()
    manifest = (runtime / "manifest.json").read_text()
    assert "secret-local-key" not in manifest
    if role == "complete":
        workflow = json.loads(manifest)["configuration"]["interactive_workflow"]
        assert workflow in arguments
        assert "implement and run relevant checks in the same session" in workflow
        assert "Awesome DESIGN.md" in workflow
    else:
        assert arguments.count("--append-system-prompt") == 1

    capped = replace(profile, execution_policy={"max_cost_usd": "1"})
    with pytest.raises(ProviderError, match="cost cap"):
        await provider.run_interactive(capped, str(checkout))


@pytest.mark.asyncio
async def test_rpc_conversation_exposes_model_usage_for_task_rework_costs(tmp_path: Path) -> None:
    executable = tmp_path / 'fake-pi'
    executable.write_text(
        "#!/usr/bin/env python3\nimport json, sys\n"
        "for line in sys.stdin:\n"
        " c = json.loads(line)\n"
        " print(json.dumps({'type': 'response', 'id': c['id'], 'command': c['type'], 'success': True}), flush=True)\n"
        " if c['type'] == 'prompt':\n"
        "  print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'responseId': 'rpc-response-1', 'usage': {'input': 500, 'output': 500, 'cacheRead': 10000, 'cost': {'total': 0.007}}, 'content': [], 'stopReason': 'stop'}}), flush=True)\n"
        "  print(json.dumps({'type': 'agent_end'}), flush=True)\n"
    )
    executable.chmod(0o755)
    profile = AgentProfile('advisor', None, None, (), (), replace(_resolved_model(), pricing={'input': 2, 'output': 10, 'cacheRead': 0.1, 'cacheWrite': 2.5}, pricing_source='pi:openai'))
    provider = PiProvider(str(executable), tmp_path / 'sessions', runtime_builder=PiRuntimeSnapshotBuilder(tmp_path / 'runtime'))
    session = await provider.open_conversation(profile, str(tmp_path), 'discovery-cost-1')
    try:
        events = [event async for event in session.prompt('Diagnose')]
        usage = [event for event in events if event.type == 'model.usage']
        assert events[0].type == "agent.selected"
        assert events[0].payload["profile"] == "advisor"
        assert events[0].payload["model"] == "qwen"
        assert "api_key" not in events[0].payload
        assert len(usage) == 1
        assert usage[0].payload['cost_usd'] == '0.007'
        assert usage[0].payload['profile'] == 'advisor'
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_model_usage_is_emitted_once_and_survives_a_later_failure(tmp_path: Path) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\nimport json\n"
        "m = {'role': 'assistant', 'responseId': 'response-1', 'timestamp': 123, 'usage': {'input': 1000, 'output': 1000, 'cacheRead': 10000, 'cacheWrite': 0, 'cost': {'total': 0.013}}, 'content': [{'type': 'text', 'text': 'Work'}], 'stopReason': 'toolUse'}\n"
        "for kind in ('message_update', 'message_end', 'turn_end'): print(json.dumps({'type': kind, 'message': m}))\n"
        "print(json.dumps({'type': 'tool_execution_start', 'toolName': 'bash'}))\n"
    )
    executable.chmod(0o755)
    model = SimpleNamespace(**{
        **asdict(_resolved_model()),
        'pricing': {'input': 2, 'output': 10, 'cacheRead': 0.1, 'cacheWrite': 2.5},
        'pricing_source': 'pi:openai',
    })
    profile = AgentProfile('implementation', None, None, (), (), model)
    captured = []

    async def capture(event):
        if event['type'] == 'model.usage':
            captured.append(event['payload'])
        if event['type'] == 'tool_execution_start':
            raise ProviderError('Interrupted after model response')

    provider = PiProvider(str(executable), tmp_path / 'sessions', runtime_builder=PiRuntimeSnapshotBuilder(tmp_path / 'runtime'))
    with pytest.raises(ProviderError, match='Interrupted'):
        await provider.run(profile, 'Work', str(tmp_path), 'TST-1-implementation-1', capture)
    assert len(captured) == 1
    assert captured[0]['cost_usd'] == '0.013'
    assert captured[0]['input_tokens'] == 1000
    assert captured[0]['cache_read_tokens'] == 10000
    assert captured[0]['profile'] == 'implementation'
    assert captured[0]['response_id'] == 'response-1'
    assert captured[0]['pricing_source'] == 'pi:openai'


def test_runtime_uses_verified_model_pricing_instead_of_synthetic_zero(tmp_path: Path) -> None:
    pricing = {'input': 2, 'output': 10, 'cacheRead': 0.1, 'cacheWrite': 2.5,
               'tiers': [{'inputTokensAbove': 272000, 'input': 4, 'output': 15, 'cacheRead': 0.2, 'cacheWrite': 5}]}
    model = SimpleNamespace(**{**asdict(_resolved_model()), 'pricing': pricing, 'pricing_source': 'pi:openai'})
    snapshot = PiRuntimeSnapshotBuilder(tmp_path / 'runtime').materialize('TST-pricing', model)
    config = json.loads((snapshot.agent_dir / 'models.json').read_text())
    assert config['providers']['omlx']['models'][0]['cost'] == pricing


def _context_retry_provider(tmp_path: Path, *, always_fail: bool = False) -> tuple[PiProvider, Path]:
    executable = tmp_path / "fake-pi"
    calls = tmp_path / "calls.jsonl"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"calls = pathlib.Path({str(calls)!r})\n"
        "with calls.open('a') as stream: stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "attempt = len(calls.read_text().splitlines())\n"
        f"if attempt == 1 or {always_fail!r}:\n"
        " print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', "
        "'content': [], 'stopReason': 'error', 'errorMessage': "
        "'Prompt too long: context window exceeded'}}))\n"
        "else:\n"
        " print(json.dumps({'type': 'final', 'output': 'done'}))\n"
    )
    executable.chmod(0o755)
    return PiProvider(str(executable), tmp_path / "sessions"), calls


@pytest.mark.asyncio
async def test_pi_provider_collects_command_watchdog_events_without_exposing_other_sessions(tmp_path, monkeypatch):
    executable = tmp_path / "fake-pi"
    events = tmp_path / "command-events.jsonl"
    executable.write_text(
        "#!/usr/bin/env python3\nimport json, os\n"
        "from pathlib import Path\n"
        "data = {'pid': 123, 'owner_pid': os.getpid(), 'timeout_seconds': 30, 'command': 'test command'}\n"
        "Path(os.environ['CARLO_COMMAND_WATCHDOG_EVENTS']).write_text(''.join(json.dumps({**data, 'kind': kind})+'\\n' for kind in ('started','timed_out')))\n"
        "print(json.dumps({'type': 'final', 'output': 'done'}))\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")
    monkeypatch.setattr(provider, "_runtime", lambda *args, **kwargs: (None, {"CARLO_COMMAND_WATCHDOG_EVENTS": str(events)}, ()))
    seen = []

    async def collect(event):
        seen.append(event)

    result = await provider.run(AgentProfile("implementation", None, None, (), ()), "Work", str(tmp_path), "CAR-commands", on_event=collect)
    assert result.output == "done"
    assert [event["kind"] for event in seen if event["type"] == "command_watchdog"] == ["started", "timed_out"]


@pytest.mark.asyncio
@pytest.mark.parametrize("launch", ["run", "open_conversation"])
async def test_pi_provider_rejects_project_local_sandbox_configuration(
    tmp_path: Path, launch: str
) -> None:
    project = tmp_path / "project"
    (project / ".pi").mkdir(parents=True)
    (project / ".pi" / "sandbox.json").write_text("{}")
    marker = tmp_path / "started"
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib\n"
        f"pathlib.Path({str(marker)!r}).touch()\n"
        "print('{\"type\": \"final\", \"output\": \"done\"}')\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")
    profile = AgentProfile("plan", None, None, (), ())

    with pytest.raises(
        ProviderError, match="project-local Pi sandbox configuration is forbidden"
    ):
        if launch == "run":
            await provider.run(profile, "Plan", str(project), "CAR-sandbox")
        else:
            await provider.open_conversation(profile, str(project), "CAR-sandbox")

    assert not marker.exists()


@pytest.mark.asyncio
async def test_pi_provider_kills_an_idle_process(tmp_path: Path) -> None:
    executable = tmp_path / "fake-pi"
    pid_file = tmp_path / "pid"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import os, pathlib, signal, time\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
        "print('{\"type\": \"agent.idle_timeout\"}', flush=True)\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "while True: time.sleep(1)\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(
        str(executable),
        tmp_path / "sessions",
        idle_timeout_seconds=1,
        process_stop_grace_seconds=0.1,
    )

    timeouts = []

    async def on_event(event):
        if event["type"] == "agent.idle_timeout":
            timeouts.append((event["payload"], provider.status("CAR-idle")))
            raise OSError("capture unavailable")

    with pytest.raises(ProviderError, match="no events for 1s"):
        await provider.run(
            AgentProfile("implementation", None, None, (), ()),
            "Implement",
            str(tmp_path),
            "CAR-idle", on_event=on_event,
        )
    assert timeouts == [({"session_id": "CAR-idle", "profile": "implementation", "timeout_seconds": 1}, "running")]

    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


@pytest.mark.asyncio
async def test_stop_tasks_kills_all_matching_pi_sessions_only(tmp_path: Path) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text("#!/usr/bin/env python3\nimport time\nwhile True: time.sleep(1)\n")
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions", process_stop_grace_seconds=0.1)
    ids = ("TST-2-technical-plan-1", "TST-2-implementation-1", "discovery-42")
    runs = [asyncio.create_task(provider.run(
        AgentProfile("implementation", None, None, (), ()), "Work", str(tmp_path), session_id
    )) for session_id in ids]
    try:
        async with asyncio.timeout(2):
            while any(provider.status(session_id) != "running" for session_id in ids):
                await asyncio.sleep(0.01)
        await provider.stop_tasks(("TST-1", "TST-2"))
        assert [provider.status(session_id) for session_id in ids] == ["idle", "idle", "running"]
    finally:
        await provider.stop("discovery-42")
        await asyncio.gather(*runs, return_exceptions=True)


@pytest.mark.asyncio
async def test_pi_provider_resumes_once_after_context_compaction(tmp_path: Path) -> None:
    provider, calls_path = _context_retry_provider(tmp_path)
    seen: list[str] = []

    async def collect(event: dict[str, Any]) -> None:
        seen.append(str(event["type"]))

    result = await provider.run(
        AgentProfile("implementation", None, None, (), ()),
        "Implement everything",
        str(tmp_path),
        "CAR-1-implementation-1",
        collect,
    )

    assert result.output == "done"
    calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
    assert len(calls) == 2
    assert "Implement everything" in calls[0]
    assert "Continue from the compacted session and finish the current task." in calls[1]
    assert "Implement everything" not in calls[1]
    assert all("CAR-1-implementation-1" in call for call in calls)
    assert "context_compaction_retry" in seen


@pytest.mark.asyncio
async def test_compaction_resume_keeps_one_session_tool_budget(tmp_path: Path) -> None:
    executable = tmp_path / "fake-pi"
    counter = tmp_path / "runs"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib\n"
        f"counter = pathlib.Path({str(counter)!r})\n"
        "run = int(counter.read_text()) if counter.exists() else 0\n"
        "counter.write_text(str(run + 1))\n"
        "if run == 0:\n"
        "  for _ in range(2): print(json.dumps({'type': 'tool_execution_start', 'toolName': 'read'}))\n"
        "  print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'content': [], 'stopReason': 'error', 'errorMessage': 'Prompt too long: exceeds max context window'}}))\n"
        "else:\n"
        "  print(json.dumps({'type': 'final', 'output': os.environ['CARLO_MAX_TOOL_CALLS']}))\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")
    result = await provider.run(
        AgentProfile("implementation", None, None, (), ()), "Do it", str(tmp_path),
        "CAR-1-implementation-1", max_tool_calls=3,
    )
    assert result.output == "1"


@pytest.mark.asyncio
async def test_pi_provider_retries_context_compaction_only_once(tmp_path: Path) -> None:
    provider, calls_path = _context_retry_provider(tmp_path, always_fail=True)

    with pytest.raises(ContextLimitError):
        await provider.run(
            AgentProfile("implementation", None, None, (), ()),
            "Implement",
            str(tmp_path),
            "CAR-2-implementation-1",
        )

    assert len(calls_path.read_text().splitlines()) == 2


def _output_limit_provider(
    tmp_path: Path, *, always_truncate: bool = False, empty_output: bool = False,
) -> tuple[PiProvider, Path]:
    executable = tmp_path / "fake-pi"
    calls = tmp_path / "calls.jsonl"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        f"calls = pathlib.Path({str(calls)!r})\n"
        "with calls.open('a') as stream: stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "attempt = len(calls.read_text().splitlines())\n"
        "catalog = pathlib.Path('catalog.txt')\n"
        "if attempt == 1:\n"
        " catalog.write_text('partial work')\n"
        " print(json.dumps({'type': 'tool_execution_start', 'toolName': 'write'}))\n"
        " print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'toolUse', 'content': [{'type': 'text', 'text': 'Starting work'}]}}))\n"
        f"if attempt == 1 or {always_truncate!r}:\n"
        f" content = [] if {empty_output!r} else [{{'type': 'text', 'text': 'I will create the catalog now'}}]\n"
        " print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'length', 'content': content, 'usage': {'output': 16384}}}))\n"
        "else:\n"
        " assert catalog.read_text() == 'partial work'\n"
        " catalog.write_text('completed work')\n"
        " print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'stop', 'content': [{'type': 'text', 'text': 'Implemented and checked'}]}, 'remainingBudget': os.environ.get('CARLO_MAX_TOOL_CALLS')}))\n"
        "print(json.dumps({'type': 'agent_end'}))\n"
    )
    executable.chmod(0o755)
    return PiProvider(str(executable), tmp_path / "sessions"), calls


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_output", [False, True])
async def test_output_limit_continues_saved_work_before_returning_success(
    tmp_path: Path, empty_output: bool,
) -> None:
    provider, calls_path = _output_limit_provider(tmp_path, empty_output=empty_output)
    seen = []

    async def collect(event):
        seen.append(event)

    result = await provider.run(
        AgentProfile("implementation", None, None, (), ()),
        "Create and verify the catalog", str(tmp_path), "CAR-output-limit", collect,
        max_tool_calls=3,
    )

    assert result.output == "Implemented and checked"
    assert (tmp_path / "catalog.txt").read_text() == "completed work"
    calls = [json.loads(line) for line in calls_path.read_text().splitlines()]
    assert len(calls) == 2
    assert all(call[call.index("--session-id") + 1] == "CAR-output-limit" for call in calls)
    assert calls[1][-1] != calls[0][-1]
    assert result.events[-2]["remainingBudget"] == "2"
    assert sum(event["type"] == "tool_execution_start" for event in result.events) == 1
    assert any(event["type"] == "output_limit_retry" for event in seen)


@pytest.mark.asyncio
async def test_repeated_output_limit_raises_instead_of_returning_partial_success(
    tmp_path: Path,
) -> None:
    provider, calls_path = _output_limit_provider(tmp_path, always_truncate=True)

    with pytest.raises(OutputLimitError, match="output token limit"):
        await provider.run(
            AgentProfile("implementation", None, None, (), ()),
            "Create and verify the catalog", str(tmp_path), "CAR-output-limit",
        )

    assert len(calls_path.read_text().splitlines()) == 2
    assert (tmp_path / "catalog.txt").read_text() == "partial work"


@pytest.mark.asyncio
async def test_pi_provider_resolves_project_boundary_in_successful_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    project_link = tmp_path / "project-link"
    project_link.symlink_to(project, target_is_directory=True)
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "print(json.dumps({'type': 'agent_start'}))\n"
        "print(json.dumps({'type': 'tool_execution_start', 'toolName': 'read', 'args': {'path': 'README.md'}}))\n"
        "print(json.dumps({'type': 'final', 'output': json.dumps({'brief_markdown': 'B', 'plan_markdown': 'P', 'metadata': {}}), 'argv': sys.argv[1:]}))\n"
    )
    executable.chmod(0o755)
    sessions = tmp_path / "sessions"
    skill_root = tmp_path / "skills"
    (skill_root / "carlo-planning").mkdir(parents=True)
    provider = PiProvider(str(executable), sessions, skill_root)
    profile = AgentProfile(
        name="plan",
        model="openai/gpt-5",
        effort="high",
        tools=("read", "grep", "find", "ls"),
        skills=("carlo-planning",),
    )

    seen: list[str] = []

    async def collect(event: dict[str, Any]) -> None:
        seen.append(str(event["type"]))

    original_create_subprocess_exec = asyncio.create_subprocess_exec
    subprocess_cwds: list[str] = []

    async def capture_subprocess_cwd(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        subprocess_cwds.append(kwargs["cwd"])
        return await original_create_subprocess_exec(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture_subprocess_cwd)

    result = await provider.run(
        profile, "Inspect the repo", str(project_link), "CAR-1-plan-1", collect
    )

    assert json.loads(result.output)["plan_markdown"] == "P"
    assert seen == ["agent.selected", "agent_start", "tool_execution_start", "final", "agent.execution_completed"]
    assert [event["type"] for event in result.events] == seen[1:-1]
    assert subprocess_cwds == [str(project.resolve())]
    argv = result.events[-1]["argv"]
    assert argv == [
        "--no-skills", "--mode", "json", "--print", "--approve", "--session-id", "CAR-1-plan-1",
        "--session-dir", str(sessions), "--append-system-prompt", PROJECT_DELIVERY_PROMPT.read_text(), "--model", "openai/gpt-5",
        "--thinking", "high", "--tools", "read",
        "--skill", str(skill_root / "carlo-planning"),
        "--extension", str(Path(__file__).resolve().parents[2] / "extensions" / "carlo-execution-guard.mjs"),
        "Inspect the repo",
    ]


@pytest.mark.asyncio
async def test_implementation_run_loads_preexecution_budget_guard(tmp_path: Path) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "print(json.dumps({'type': 'final', 'output': 'done', 'argv': sys.argv[1:], "
        "'budget': os.environ.get('CARLO_MAX_TOOL_CALLS')}))\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")
    result = await provider.run(
        AgentProfile("implementation", None, None, (), ()), "Do it", str(tmp_path),
        "CAR-1-implementation-1", max_tool_calls=2,
    )
    assert result.events[-1]["budget"] == "2"
    assert "carlo-execution-guard.mjs" in " ".join(result.events[-1]["argv"])


@pytest.mark.asyncio
async def test_pi_provider_reports_budget_exceeded_as_distinct_outcome(tmp_path: Path) -> None:
    from carlo.execution_telemetry import ToolBudgetExceeded

    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "sys.stderr.write('CARLO_TOOL_BUDGET_EXCEEDED\\n')\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")
    with pytest.raises(ToolBudgetExceeded):
        await provider.run(
            AgentProfile("implementation", None, None, (), ()), "Do it", str(tmp_path),
            "CAR-1-implementation-1", max_tool_calls=2,
        )


@pytest.mark.asyncio
async def test_pi_provider_reports_assistant_api_error(tmp_path: Path) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({'type': 'message_end', 'message': {"
        "'role': 'assistant', 'content': [], 'stopReason': 'error', "
        "'errorMessage': '400: function tools require /v1/responses'}}))\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")

    with pytest.raises(
        ProviderError, match=r"400: function tools require /v1/responses"
    ):
        await provider.run(
            AgentProfile("plan", None, None, (), ()),
            "Plan",
            str(tmp_path),
            "CAR-2-plan",
        )


@pytest.mark.asyncio
async def test_pi_debug_writes_replay_without_api_key(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({'type': 'final', 'output': 'done'}))\n"
    )
    executable.chmod(0o755)
    runtime_root = tmp_path / "runtime"
    provider = PiProvider(
        str(executable),
        tmp_path / "sessions",
        runtime_builder=PiRuntimeSnapshotBuilder(runtime_root),
        debug=True,
    )
    profile = AgentProfile(
        "plan", None, None, (), (), resolved_model=_resolved_model()
    )

    with caplog.at_level(logging.DEBUG, logger="carlo.provider"):
        await provider.run(
            profile, "Inspect this repository", str(tmp_path), "CAR-3-plan"
        )

    debug_dir = runtime_root / "CAR-3-plan"
    assert (debug_dir / "instruction.md").read_text() == "Inspect this repository"
    replay = (debug_dir / "replay.sh").read_text()
    assert "secret-local-key" not in replay
    assert "CARLO_PI_MODEL_API_KEY" in replay
    assert "instruction.md" in replay
    assert "Pi debug launch session=CAR-3-plan" in caplog.text
    assert "secret-local-key" not in caplog.text


@pytest.mark.asyncio
async def test_pi_provider_loads_managed_superpowers_and_frontend_skill(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "print(json.dumps({'type': 'final', 'output': 'done', 'argv': sys.argv[1:]}))\n"
    )
    executable.chmod(0o755)
    root = tmp_path / "managed"
    superpowers = root / "checkouts" / "superpowers" / ("a" * 40)
    ponytail = root / "checkouts" / "ponytail" / ("c" * 40)
    frontend = root / "checkouts" / "frontend-design" / ("b" * 40) / "skills" / "frontend-design"
    superpowers.mkdir(parents=True)
    ponytail.mkdir(parents=True)
    frontend.mkdir(parents=True)
    (frontend / "SKILL.md").write_text("---\nname: frontend-design\n---\n")
    manifest = root / "revisions.json"
    manifest.write_text(json.dumps({"superpowers": "a" * 40, "frontend-design": "b" * 40, "ponytail": "c" * 40}))
    provider = PiProvider(
        str(executable),
        tmp_path / "sessions",
        resource_root=root,
        managed_packages=("superpowers", "ponytail"),
        managed_skills={"frontend-design": "skills/frontend-design"},
        resource_manifest=manifest,
    )
    replacement_manifest = json.dumps({"superpowers": "c" * 40})
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"pathlib.Path({str(manifest)!r}).write_text({replacement_manifest!r})\n"
        "print(json.dumps({'type': 'final', 'output': 'done', 'argv': sys.argv[1:]}))\n"
    )

    result = await provider.run(
        AgentProfile(
            "plan",
            None,
            None,
            (),
            ("frontend-design",),
            packages=("superpowers", "ponytail"),
        ),
        "Plan the frontend",
        str(tmp_path),
        "CAR-4-plan",
    )

    argv = result.events[-1]["argv"]
    assert argv[:5] == ["--no-skills", "-e", str(superpowers), "-e", str(ponytail)]
    assert ["--skill", str(frontend)] == argv[argv.index("--skill"):argv.index("--skill") + 2]
    assert result.resource_revisions == {
        "superpowers": "a" * 40,
        "frontend-design": "b" * 40,
        "ponytail": "c" * 40,
    }


@pytest.mark.asyncio
async def test_pi_provider_allows_selected_skill_through_runtime_sandbox(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({'type': 'final', 'output': 'done'}))\n"
    )
    executable.chmod(0o755)
    project = tmp_path / "project"
    project.mkdir()
    skill_root = tmp_path / "skills"
    skill = skill_root / "carlo-runtime"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: carlo-runtime\n---\n")
    runtime_root = tmp_path / "runtime"
    provider = PiProvider(
        str(executable),
        tmp_path / "sessions",
        skill_root=skill_root,
        runtime_builder=PiRuntimeSnapshotBuilder(runtime_root),
    )

    await provider.run(
        AgentProfile(
            "implementation",
            None,
            None,
            (),
            ("carlo-runtime",),
            resolved_model=_resolved_model(),
        ),
        "Implement",
        str(project),
        "CAR-4-implementation",
    )

    sandbox = json.loads(
        (runtime_root / "CAR-4-implementation" / "sandbox.json").read_text()
    )
    assert str(skill.resolve()) in sandbox["filesystem"]["allowRead"]


@pytest.mark.asyncio
async def test_pi_provider_loads_only_packages_selected_by_the_profile(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "print(json.dumps({'type': 'final', 'output': 'done', 'argv': sys.argv[1:]}))\n"
    )
    executable.chmod(0o755)
    root = tmp_path / "managed"
    superpowers = root / "checkouts" / "superpowers" / ("a" * 40)
    ponytail = root / "checkouts" / "ponytail" / ("b" * 40)
    superpowers.mkdir(parents=True)
    ponytail.mkdir(parents=True)
    manifest = root / "revisions.json"
    manifest.write_text(
        json.dumps({"superpowers": "a" * 40, "ponytail": "b" * 40})
    )
    provider = PiProvider(
        str(executable),
        tmp_path / "sessions",
        resource_root=root,
        managed_packages=("superpowers", "ponytail"),
        resource_manifest=manifest,
    )

    result = await provider.run(
        AgentProfile("plan", None, None, (), (), packages=("ponytail",)),
        "Plan",
        str(tmp_path),
        "CAR-5-plan",
    )

    argv = result.events[-1]["argv"]
    assert ["--no-skills", "-e", str(ponytail)] == argv[:3]
    assert str(superpowers) not in argv


def test_root_git_skill_is_passed_explicitly_to_pi(tmp_path: Path) -> None:
    from carlo.provider import ResolvedPiPackage

    checkout = tmp_path / "kor"
    checkout.mkdir()
    (checkout / "SKILL.md").write_text("---\nname: kor\n---\n")
    package = ResolvedPiPackage(
        1, "git:github.com/matteogaito/kor", "git:github.com/matteogaito/kor",
        "a" * 40, str(checkout), {"skills": ["kor"]},
    )
    provider = PiProvider("pi", tmp_path / "sessions")

    assert provider._package_arguments((package,), {}) == [
        "--skill", str(checkout / "SKILL.md")
    ]


@pytest.mark.asyncio
async def test_pi_provider_loads_resolved_package_artifacts(tmp_path: Path) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "print(json.dumps({'type': 'final', 'output': 'done', 'argv': sys.argv[1:]}))\n"
    )
    executable.chmod(0o755)
    first = tmp_path / "pippo"
    second = tmp_path / "tools"
    first.mkdir()
    second.mkdir()
    packages = (
        ResolvedPiPackage(1, "npm:pippo", "npm:pippo", "1.5.0", str(first), {"skills": ["pippo"]}),
        ResolvedPiPackage(2, "git:tools", "git:tools", "a" * 40, str(second), {"skills": []}),
    )
    provider = PiProvider(str(executable), tmp_path / "sessions")

    result = await provider.run(
        AgentProfile("implementation", None, None, (), (), packages=packages),
        "Implement",
        str(tmp_path),
        "CAR-8-implementation",
    )

    assert result.events[-1]["argv"][:5] == ["--no-skills", "-e", str(first), "-e", str(second)]
    assert result.loaded_packages == {"npm:pippo": "1.5.0", "git:tools": "a" * 40}


def test_pi_provider_omits_unsandboxed_builtin_filesystem_tools(tmp_path: Path) -> None:
    provider = PiProvider("pi", tmp_path / "sessions")

    arguments = provider._profile_arguments(
        AgentProfile("implementation", None, None, ("read", "bash", "grep", "find", "ls"), ())
    )

    assert arguments == ["--append-system-prompt", PROJECT_DELIVERY_PROMPT.read_text(), "--tools", "read,bash"]


@pytest.mark.asyncio
@pytest.mark.parametrize("launch", ["run", "open_conversation"])
async def test_pi_provider_requires_rg_for_resolved_sandbox_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launch: str
) -> None:
    package_root = tmp_path / "pi-sandbox"
    package_root.mkdir()
    marker = tmp_path / "started"
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/python3\n"
        "import pathlib\n"
        f"pathlib.Path({str(marker)!r}).touch()\n"
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", "")
    provider = PiProvider(str(executable), tmp_path / "sessions")
    profile = AgentProfile(
        "implementation",
        None,
        None,
        (),
        (),
        packages=(
            ResolvedPiPackage(1, "npm:pi-sandbox", "npm:pi-sandbox", "1.0.0", str(package_root), {}),
        ),
    )

    with pytest.raises(ProviderError, match="pi-sandbox requires rg on PATH"):
        if launch == "run":
            await provider.run(profile, "Implement", str(tmp_path), "CAR-rg")
        else:
            await provider.open_conversation(profile, str(tmp_path), "CAR-rg")

    assert not marker.exists()


@pytest.mark.asyncio
async def test_pi_provider_rejects_selected_managed_skill_missing_from_snapshot(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({'type': 'final', 'output': 'done'}))\n"
    )
    executable.chmod(0o755)
    root = tmp_path / "managed"
    root.mkdir()
    manifest = root / "revisions.json"
    manifest.write_text("{}")
    provider = PiProvider(
        str(executable),
        tmp_path / "sessions",
        resource_root=root,
        managed_skills={"frontend-design": "skills/frontend-design"},
        resource_manifest=manifest,
    )

    with pytest.raises(ProviderError, match="managed Pi skill is unavailable"):
        await provider.run(
            AgentProfile("plan", None, None, (), ("frontend-design",)),
            "Plan",
            str(tmp_path),
            "CAR-6-plan",
        )


@pytest.mark.asyncio
async def test_pi_provider_reports_only_skills_actually_invoked_or_read(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({'type': 'tool_execution_start', 'toolCallId': 'skill-ok', "
        "'toolName': 'read', 'args': {'path': '/pi/skills/frontend-design/SKILL.md'}}))\n"
        "print(json.dumps({'type': 'tool_execution_end', 'toolCallId': 'skill-ok', "
        "'toolName': 'read', 'isError': False}))\n"
        "print(json.dumps({'type': 'tool_execution_start', 'toolCallId': 'skill-failed', "
        "'toolName': 'read', 'args': {'path': '/pi/skills/database/SKILL.md'}}))\n"
        "print(json.dumps({'type': 'tool_execution_end', 'toolCallId': 'skill-failed', "
        "'toolName': 'read', 'isError': True}))\n"
        "print(json.dumps({'type': 'tool_execution_start', 'toolName': 'read', "
        "'args': {'path': '/repo/README.md'}}))\n"
        "print(json.dumps({'type': 'final', 'output': 'done'}))\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")

    result = await provider.run(
        AgentProfile("plan", None, None, (), ("carlo-planning",)),
        "/skill:carlo-planning Plan the change",
        str(tmp_path),
        "CAR-2-plan",
    )

    assert result.used_skills == ("carlo-planning", "frontend-design")

    malformed = await provider.run(
        AgentProfile("plan", None, None, (), ()),
        "/skill:   Plan the change",
        str(tmp_path),
        "CAR-3-plan",
    )
    assert malformed.used_skills == ("frontend-design",)


@pytest.mark.asyncio
async def test_pi_provider_accepts_json_events_larger_than_asyncio_default(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({'type': 'tool_execution_end', 'result': 'x' * 70000}))\n"
        "print(json.dumps({'type': 'final', 'output': 'plan ready'}))\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")

    result = await provider.run(
        AgentProfile("plan", None, None, (), ()),
        "Plan",
        str(tmp_path),
        "CAR-2-plan-1",
    )

    assert result.output == "plan ready"
    assert len(result.events[0]["result"]) == 70000


@pytest.mark.asyncio
async def test_pi_provider_rejects_a_json_event_larger_than_four_mebibytes(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "print(json.dumps({'type': 'tool_execution_end', 'result': 'x' * (4 * 1024 * 1024)}))\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")

    with pytest.raises(ProviderError, match="larger than 4 MiB"):
        await provider.run(
            AgentProfile("plan", None, None, (), ()),
            "Plan",
            str(tmp_path),
            "CAR-3-plan-1",
        )


@pytest.mark.asyncio
async def test_pi_provider_streams_a_persisted_rpc_conversation(tmp_path: Path) -> None:
    assert hasattr(PiProvider, "open_conversation"), "RPC conversations are missing"
    executable = Path(__file__).parent / "fixtures" / "fake_pi_rpc.py"
    executable.chmod(0o755)
    sessions = tmp_path / "sessions"
    skill = tmp_path / "skill"
    skill.mkdir()
    guard = tmp_path / "guard.mjs"
    guard.write_text("export default () => {}")
    provider = PiProvider(str(executable), sessions)
    profile = AgentProfile(
        name="discovery",
        model="openai/gpt-5.6-sol",
        effort="high",
        tools=("read", "bash", "grep", "find", "ls"),
        skills=(str(skill),),
    )

    session = await provider.open_conversation(
        profile,
        str(tmp_path),
        "discovery-42",
        extensions=(guard,),
        environment={"CARLO_DISCOVERY_COMMANDS": '["make verify"]'},
    )
    image = {"type": "image", "data": "cG5n", "mimeType": "image/png"}
    events = [
        event async for event in session.prompt("Inspect auth", images=(image,))
    ]
    assert [event.type for event in events] == [
        "agent.selected",
        "agent_start",
        "message_update",
        "message_update",
        "tool_execution_start",
        "tool_execution_end",
        "agent_end",
        "agent.execution_completed",
    ]
    assert "".join(str(event.payload.get("delta", "")) for event in events) == "Repository inspected."

    state = await session.get_state()
    assert state.session_id == "discovery-42"
    assert state.session_file == "/sessions/discovery-42.jsonl"
    assert state.context_percent == 12.5
    assert state.raw["discoveryCommands"] == '["make verify"]'
    assert state.raw["lastPrompt"] == {
        "id": "carlo-1",
        "type": "prompt",
        "message": "Inspect auth",
        "images": [image],
    }
    assert state.raw["argv"] == [
        "--no-skills", "--mode", "rpc", "--approve", "--session-id", "discovery-42",
        "--session-dir", str(sessions), "--append-system-prompt", PROJECT_DELIVERY_PROMPT.read_text(), "--model", "openai/gpt-5.6-sol",
        "--thinking", "high", "--tools", "read,bash",
        "--skill", str(skill), "--extension", str(guard),
    ]
    entries, cursor = await session.get_entries()
    assert entries == [{"id": "entry-1", "type": "message"}]
    assert cursor == "entry-1"
    assert await session.compact("Keep decisions") == "Compact memory"
    await session.abort()
    await session.close()
    assert provider.status("discovery-42") == "idle"


@pytest.mark.asyncio
async def test_pi_rpc_accepts_resized_image_events_up_to_eight_mebibytes(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "for line in sys.stdin:\n"
        " command = json.loads(line)\n"
        " if command['type'] == 'prompt':\n"
        "  print(json.dumps({'id': command['id'], 'type': 'response', "
        "'command': 'prompt', 'success': True}), flush=True)\n"
        "  print(json.dumps({'type': 'message_start', 'message': "
        "{'role': 'user', 'content': command['images']}}), flush=True)\n"
        "  print(json.dumps({'type': 'agent_end'}), flush=True)\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")
    session = await provider.open_conversation(
        AgentProfile("discovery", None, None, (), ()),
        str(tmp_path),
        "discovery-large-image",
    )

    events = [
        event
        async for event in session.prompt(
            "Inspect",
            images=({"type": "image", "data": "x" * (5 * 1024 * 1024), "mimeType": "image/png"},),
        )
    ]

    assert [event.type for event in events] == ["agent.selected", "message_start", "agent_end", "agent.execution_completed"]
    await session.close()


@pytest.mark.asyncio
async def test_pi_rpc_logs_stderr_while_session_is_running(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "print('sandbox denied image worker', file=sys.stderr, flush=True)\n"
        "for _ in sys.stdin: pass\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")

    with caplog.at_level(logging.WARNING, logger="carlo.provider"):
        session = await provider.open_conversation(
            AgentProfile("discovery", None, None, (), ()),
            str(tmp_path),
            "discovery-stderr",
        )
        for _ in range(50):
            if "sandbox denied image worker" in caplog.text:
                break
            await asyncio.sleep(0.01)

        assert "Pi RPC stderr session=discovery-stderr: sandbox denied image worker" in caplog.text
        await session.close()


@pytest.mark.asyncio
async def test_pi_rpc_logs_extension_errors_while_session_is_running(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "print(json.dumps({'type': 'extension_ui_request', 'method': 'notify', "
        "'notifyType': 'error', 'message': 'sandbox initialization failed'}), flush=True)\n"
        "for _ in sys.stdin: pass\n"
    )
    executable.chmod(0o755)
    provider = PiProvider(str(executable), tmp_path / "sessions")

    with caplog.at_level(logging.WARNING, logger="carlo.provider"):
        session = await provider.open_conversation(
            AgentProfile("discovery", None, None, (), ()),
            str(tmp_path),
            "discovery-extension-error",
        )
        for _ in range(50):
            if "sandbox initialization failed" in caplog.text:
                break
            await asyncio.sleep(0.01)

        assert "Pi RPC extension session=discovery-extension-error: sandbox initialization failed" in caplog.text
        await session.close()


@pytest.mark.asyncio
async def test_pi_provider_uses_managed_model_snapshot_for_all_sessions(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-pi"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "print(json.dumps({'type': 'final', 'output': 'done', "
        "'argv': sys.argv[1:], 'agentDir': os.getenv('PI_CODING_AGENT_DIR'), "
        "'hasKey': bool(os.getenv('CARLO_PI_MODEL_API_KEY'))}))\n"
    )
    executable.chmod(0o755)
    runtime_root = tmp_path / "runtime"
    provider = PiProvider(
        str(executable),
        tmp_path / "sessions",
        runtime_builder=PiRuntimeSnapshotBuilder(runtime_root),
    )
    profile = AgentProfile("implementation", "legacy/model", None, (), (), _resolved_model())

    result = await provider.run(profile, "Implement", str(tmp_path), "CAR-9-implementation")
    final = result.events[-1]
    assert final["hasKey"] is True
    assert final["agentDir"] == str(runtime_root / "CAR-9-implementation")
    assert final["argv"][final["argv"].index("--model") + 1] == "omlx/qwen"
    assert "secret-local-key" not in json.dumps(final["argv"])

    rpc_executable = Path(__file__).parent / "fixtures" / "fake_pi_rpc.py"
    rpc_executable.chmod(0o755)
    provider.executable = str(rpc_executable)
    session = await provider.open_conversation(
        profile, str(tmp_path), "discovery-99"
    )
    state = await session.get_state()
    assert state.raw["hasModelKey"] is True
    assert state.raw["agentDir"] == str(runtime_root / "discovery-99")
    assert state.raw["argv"][state.raw["argv"].index("--model") + 1] == "omlx/qwen"
    await session.close()
