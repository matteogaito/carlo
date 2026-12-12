import asyncio
import json
import os
import signal
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from carlo.domain import TaskStage, TaskStatus, transition
from carlo.git import Checkout
from carlo.models import Attempt, Event, PlanRevision, Project, Task, ValidationRun
from carlo.orchestrator import ImplementationPipeline, Orchestrator, TaskStopRequested, _terminate_validation, _validation_command_key, _missing_requested_xcode_tests
from carlo.worker import _run_implementation_with_stop
from tests.test_orchestration import empty_orchestration_store
from tests.fakes import init_validation_repository


def test_validation_identity_preserves_shell_expansion_and_control_operators():
    assert _validation_command_key("echo '$TOKEN'") != _validation_command_key('echo "$TOKEN"')
    assert _validation_command_key("echo 'a && b'") != _validation_command_key("echo a && b")
    assert _validation_command_key("  '/usr/bin/true'  ") == _validation_command_key('/usr/bin/true')


def test_requested_xcode_suites_are_checked_in_shell_command_chains():
    assert _missing_requested_xcode_tests(
        ['true', '&&', 'xcodebuild', 'test', '-only-testing:AppTests/RequiredTests'], ''
    ) == ['AppTests/RequiredTests']


@pytest.mark.asyncio
async def test_structured_skips_survive_successful_trailing_output_and_reach_retry_feedback(tmp_path, monkeypatch):
    init_validation_repository(tmp_path)
    executable = tmp_path / 'xcodebuild'
    executable.write_text('#!/bin/sh\necho Testing started\nexit 0\n')
    executable.chmod(0o755)
    report = {'bundle': 'result.xcresult', 'passed': 0, 'failed': 0, 'skipped': 7,
              'missing': [], 'requested': True, 'skipped_tests': ['AppUITests/SettingsTests/testOpen'],
              'skip_reasons': [{'test': 'AppUITests/SettingsTests/testOpen', 'message': 'Guard skipped before launch',
                                'file': 'SettingsTests.swift', 'line': '35'}]}

    async def results(directory, report_directory):
        return [report] if list(directory.glob('*.json')) else []

    monkeypatch.setattr('carlo.orchestrator.read_results', results)
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(name='Test', key='TST', repository_path=str(tmp_path))
        task = Task(id='TST-1', project=project, sequence=1, title='Test', goal='Validate', status=TaskStatus.IN_PROGRESS, stage=TaskStage.VALIDATING)
        plan = PlanRevision(task=task, revision=1, brief_markdown='Brief', plan_markdown='Plan', metadata_json={
            'validation_commands': [f'{shlex.quote(str(executable))} test -quiet -only-testing:AppUITests/SettingsTests',
                                    f"{shlex.quote(sys.executable)} -c \"print('BUILD SUCCEEDED' * 1000)\""],
        })
        session.add_all([task, plan])
        await session.flush()
        attempt = Attempt(task_id=task.id, number=1, instruction='Validate', outcome='validation_failed')
        session.add(attempt)
        await session.commit()
    try:
        pipeline = ImplementationPipeline(factory, object(), tmp_path / 'artifacts')
        batch = await pipeline._validate(task, plan, Checkout('main', tmp_path), attempt.id, 1)
        assert not batch.passed
        assert '0 passed, 0 failed, 7 skipped' in batch.summary
        assert 'Guard skipped before launch' in batch.summary
        assert 'BUILD SUCCEEDED' not in batch.summary
        async with factory() as session:
            runs = list(await session.scalars(select(ValidationRun).order_by(ValidationRun.id)))
            assert (runs[0].classification, runs[1].classification) == ('TESTS_SKIPPED', 'VERIFIED')
            event = await session.scalar(select(Event).where(Event.type == 'validation.completed').order_by(Event.sequence))
            assert event.payload['test_results'][0]['skipped'] == 7
        assert 'Guard skipped before launch' in await pipeline._latest_validation_feedback(task.id)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_validation_runs_catalog_compile_and_following_checks_as_a_shell_program(tmp_path):
    init_validation_repository(tmp_path)
    script = tmp_path / 'catalog.py'
    script.write_text(
        "import argparse, json, sys\nfrom pathlib import Path\n"
        "p = argparse.ArgumentParser(); p.add_argument('--output-directory'); a = p.parse_args()\n"
        "Path(a.output_directory).mkdir(parents=True)\n"
        "Path('args.json').write_text(json.dumps(sys.argv[1:]))\n"
    )
    output = tmp_path / 'compiled catalog'
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} --output-directory {shlex.quote(str(output))} && test -d {shlex.quote(str(output))} && printf 'catalog verified\\n'"
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(name='Test', key='TST', repository_path=str(tmp_path))
        task = Task(id='TST-1', project=project, sequence=1, title='Catalog', goal='Compile', status=TaskStatus.IN_PROGRESS, stage=TaskStage.VALIDATING)
        plan = PlanRevision(task=task, revision=1, brief_markdown='Brief', plan_markdown='Plan', metadata_json={'validation_commands': [command]})
        session.add_all([project, task, plan])
        await session.flush()
        attempt = Attempt(task_id=task.id, number=1, instruction='Validate')
        session.add(attempt)
        await session.commit()
    pipeline = ImplementationPipeline(factory, object(), tmp_path / 'artifacts')
    try:
        batch = await pipeline._validate(task, plan, Checkout('main', tmp_path), attempt.id, 1)
        assert batch.passed, batch.summary
        assert json.loads((tmp_path / 'args.json').read_text()) == ['--output-directory', str(output)]
        assert 'catalog verified' in batch.summary
        plan.metadata_json = {'validation_commands': [
            "mkdir -p .artifacts/xcode/report && "
            "printf '<testsuite><testcase name=\"test_catalog\"/></testsuite>' > .artifacts/xcode/report/junit.xml && "
            "printf 'started' > marker.txt && false && touch should-not-run"
        ]}
        batch = await pipeline._validate(task, plan, Checkout('main', tmp_path), attempt.id, 2)
        assert not batch.passed
        assert (tmp_path / 'marker.txt').read_text() == 'started'
        assert not (tmp_path / 'should-not-run').exists()
        assert (tmp_path / 'artifacts' / task.id / 'attempt-2' / 'validation-1.report' / 'project' / 'junit.xml').is_file()
        plan.metadata_json = {'validation_commands': ['false | cat']}
        batch = await pipeline._validate(task, plan, Checkout('main', tmp_path), attempt.id, 3)
        assert not batch.passed, 'A pipe must not hide the failing check'
        plan.metadata_json = {'validation_commands': ['cat <<\'EOF\' > heredoc.txt\nliteral "unclosed\nEOF']}
        batch = await pipeline._validate(task, plan, Checkout('main', tmp_path), attempt.id, 4)
        assert batch.passed, batch.summary
        assert (tmp_path / 'heredoc.txt').read_text() == 'literal "unclosed\n'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("deny_direct", [False, True])
async def test_denied_group_cleanup_falls_back_to_the_owned_process(monkeypatch, deny_direct):
    class Process:
        pid = 123456
        returncode = None
        signals = []

        def send_signal(self, sig):
            self.signals.append(sig)
            if deny_direct:
                raise PermissionError(1, "Operation not permitted")
            self.returncode = -sig

        async def wait(self):
            if self.returncode is None:
                raise TimeoutError
            return self.returncode

    def denied(*args):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr("carlo.orchestrator.os.killpg", denied)
    process = Process()
    warnings = await _terminate_validation(process)
    assert warnings and all("denied" in item for item in warnings)
    assert process.signals == ([signal.SIGTERM, signal.SIGKILL] if deny_direct else [signal.SIGTERM])
    assert (process.returncode is None) is deny_direct


@pytest.mark.asyncio
async def test_unstoppable_validation_blocks_without_automatic_recovery(tmp_path, monkeypatch):
    init_validation_repository(tmp_path)
    monkeypatch.setattr("carlo.orchestrator.VALIDATION_TIMEOUT_SECONDS", 0.2)
    processes = []

    async def denied_cleanup(process):
        processes.append(process)
        return ["SIGKILL denied: Operation not permitted"]

    monkeypatch.setattr("carlo.orchestrator._terminate_validation", denied_cleanup)
    engine, factory = await empty_orchestration_store()
    command = f"{shlex.quote(sys.executable)} -c 'import time;time.sleep(60)'"
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        task = Task(id="TST-1", project=project, sequence=1, title="Timeout", goal="Finish", status=TaskStatus.IN_PROGRESS, stage=TaskStage.VALIDATING)
        plan = PlanRevision(task=task, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"validation_commands": [command]})
        session.add_all([project, task, plan])
        await session.flush()
        attempt = Attempt(task_id=task.id, number=1, instruction="Validate")
        session.add(attempt)
        await session.commit()
    pipeline = ImplementationPipeline(factory, object(), tmp_path / "artifacts")

    async def run(task_id):
        return await pipeline._validate(task, plan, Checkout("main", tmp_path), attempt.id, 1)

    orchestrator = Orchestrator(engine, factory, run)
    try:
        assert await orchestrator.run_next() == task.id
        async with factory() as session:
            current = await session.get(Task, task.id)
            assert current.stage == TaskStage.BLOCKED
            row = await session.scalar(select(ValidationRun).where(ValidationRun.task_id == task.id))
            assert row.classification == "TIMED_OUT" and row.exit_code == 124
            assert "is still running" in row.summary
            event = await session.scalar(select(Event).where(Event.task_id == task.id, Event.type == "execution.blocked"))
            assert "could not be stopped" in event.payload["reason"]
        assert await orchestrator.run_next() is None
        assert len(processes) == 1
    finally:
        for process in processes:
            await _terminate_validation(process)
        await engine.dispose()


@pytest.mark.asyncio
async def test_timeout_is_recorded_when_final_group_kill_is_denied(tmp_path, monkeypatch):
    init_validation_repository(tmp_path)
    monkeypatch.setattr("carlo.orchestrator.VALIDATION_TIMEOUT_SECONDS", 0.3)
    real_killpg = os.killpg

    def deny_final_kill(pid, sig):
        if sig == signal.SIGKILL:
            raise PermissionError(1, "Operation not permitted")
        real_killpg(pid, sig)

    monkeypatch.setattr("carlo.orchestrator.os.killpg", deny_final_kill)
    command = f"{shlex.quote(sys.executable)} -c \"import pathlib,time;pathlib.Path('ran.txt').write_text('ran');print('ready',flush=True);time.sleep(60)\""
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        task = Task(id="TST-1", project=project, sequence=1, title="Timeout", goal="Finish", status=TaskStatus.IN_PROGRESS, stage=TaskStage.VALIDATING)
        plan = PlanRevision(task=task, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"validation_commands": [command]})
        session.add_all([project, task, plan])
        await session.flush()
        attempt = Attempt(task_id=task.id, number=1, instruction="Validate")
        session.add(attempt)
        await session.commit()
    pipeline = ImplementationPipeline(factory, object(), tmp_path / "artifacts")
    try:
        batch = await pipeline._validate(task, plan, Checkout("main", tmp_path), attempt.id, 1)
        assert not batch.passed
        assert "timed out" in batch.summary
        assert "Operation not permitted" in batch.summary
        async with factory() as session:
            row = await session.scalar(select(ValidationRun).where(ValidationRun.task_id == task.id))
            assert row.classification == "TIMED_OUT" and row.exit_code == 124
            warning = await session.scalar(select(Event).where(Event.task_id == task.id, Event.type == "validation.cleanup_warning"))
            assert warning is not None
            assert "SIGKILL" in warning.payload["reason"]
            assert warning.payload["process_exited"] is True
        (tmp_path / "ran.txt").unlink()
        batch = await pipeline._validate(task, plan, Checkout("main", tmp_path), attempt.id, 2)
        assert "not rerun" in batch.summary
        assert not (tmp_path / "ran.txt").exists()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [False, True, "during_timeout"])
async def test_validation_watchdog_streams_logs_and_kills_the_process_tree(tmp_path, monkeypatch, stop):
    init_validation_repository(tmp_path)
    monkeypatch.setattr("carlo.orchestrator.VALIDATION_TIMEOUT_SECONDS", 60 if stop is True else 0.4, raising=False)
    script = tmp_path / "hang.py"
    script.write_text(
        "import json, os, signal, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "signal.signal(signal.SIGTERM, lambda *_: Path('term.txt').write_text('TERM'))\n"
        "child = subprocess.Popen([sys.executable, '-c', "
        "'import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(60)'])\n"
        "Path('pids.json').write_text(json.dumps([os.getpid(), child.pid]))\n"
        "Path('generated-report.txt').write_text('test output')\n"
        "print('0 failed\\nVALIDATION_READY', flush=True)\n"
        "time.sleep(60)\n"
    )
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        task = Task(id="TST-1", project=project, sequence=1, title="Validate", goal="Finish", status=TaskStatus.IN_PROGRESS, stage=TaskStage.VALIDATING)
        plan = PlanRevision(task=task, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"validation_commands": [f"{sys.executable} {script}"]})
        session.add_all([project, task, plan])
        await session.flush()
        attempt = Attempt(task_id=task.id, number=1, instruction="Validate")
        session.add(attempt)
        await session.commit()

    pipeline = ImplementationPipeline(factory, object(), tmp_path / "artifacts")

    async def validate(task_id):
        return await pipeline._validate(task, plan, Checkout("main", tmp_path), attempt.id, 1)

    class Provider:
        async def stop_tasks(self, task_ids):
            pass

    job = asyncio.create_task(_run_implementation_with_stop(factory, Provider(), validate, task.id, poll_seconds=0.01) if stop else validate(task.id))
    pids = tmp_path / "pids.json"
    artifact = tmp_path / "artifacts/TST-1/attempt-1/validation-1.log"
    try:
        for _ in range(200):
            if pids.exists() and artifact.exists() and "VALIDATION_READY" in artifact.read_text():
                break
            await asyncio.sleep(0.01)
        assert pids.exists(), "validation process did not start"
        assert artifact.exists() and "VALIDATION_READY" in artifact.read_text()
        if stop == "during_timeout":
            for _ in range(200):
                if (tmp_path / "term.txt").exists():
                    break
                await asyncio.sleep(0.01)
            assert (tmp_path / "term.txt").exists(), "timeout did not begin process cleanup"
        async with factory() as session:
            running = await session.scalar(select(ValidationRun).where(ValidationRun.task_id == task.id))
            assert running.classification == "RUNNING"
            assert running.exit_code is None
            if stop:
                current = await session.get(Task, task.id)
                current.status, current.stage = transition(current.status, current.stage, "stop")
                await session.commit()
        if stop:
            with pytest.raises(TaskStopRequested):
                await asyncio.wait_for(job, 8)
        else:
            result = await asyncio.wait_for(job, 8)
            assert not result.passed
            assert "timed out" in result.summary
        for pid in json.loads(pids.read_text()):
            state = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True).stdout.strip()
            assert not state or state.startswith("Z"), (pid, state)
        async with factory() as session:
            run = await session.scalar(select(ValidationRun).where(ValidationRun.task_id == task.id))
            assert run.classification == ("CANCELLED" if stop else "TIMED_OUT")
            assert run.exit_code == (-15 if stop else 124)
            assert "VALIDATION_READY" in artifact.read_text()
            event = await session.scalar(select(Event).where(Event.task_id == task.id, Event.type == "validation.completed"))
            assert event.payload["classification"] == run.classification
        if not stop:
            original_log = artifact.read_text()
            original_pids = pids.read_text()
            repeated = await asyncio.wait_for(validate(task.id), 2)
            assert not repeated.passed
            assert "not rerun" in repeated.summary
            assert pids.read_text() == original_pids
            assert artifact.read_text() == original_log
    finally:
        if pids.exists():
            for pid in json.loads(pids.read_text()):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["source", "command"])
@pytest.mark.parametrize("recorded_tree", [False, True])
@pytest.mark.parametrize("first_quoted", [False, True])
async def test_timed_out_command_is_not_repeated_until_inputs_change(tmp_path, change, recorded_tree, first_quoted):
    init_validation_repository(tmp_path)
    script = tmp_path / "check.py"
    script.write_text("from pathlib import Path\nPath('ran.txt').write_text('checked')\n")
    source = tmp_path / "app.txt"
    source.write_text("original source\n")
    command = f"{sys.executable} {script}"
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    tree = subprocess.run(["git", "-C", str(tmp_path), "write-tree"], check=True, capture_output=True, text=True).stdout.strip()
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        task = Task(id="TST-1", project=project, sequence=1, title="Validate", goal="Finish", status=TaskStatus.IN_PROGRESS, stage=TaskStage.VALIDATING)
        plan = PlanRevision(task=task, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"validation_commands": [command]})
        session.add_all([project, task, plan])
        await session.flush()
        attempt = Attempt(task_id=task.id, number=1, instruction="Fix timeout")
        session.add(attempt)
        session.add(Event(task_id=task.id, type="validation.completed", payload={
            "command": command, "classification": "TIMED_OUT", "exit_code": 124,
            **({"source_tree": tree, "command_key": json.dumps([sys.executable, str(script)])} if recorded_tree else {}),
        }))
        await session.commit()
    pipeline = ImplementationPipeline(factory, object(), tmp_path / "artifacts")
    try:
        if first_quoted:
            plan.metadata_json = {"validation_commands": [f"  '{sys.executable}'   '{script}'  "]}
        result = await pipeline._validate(task, plan, Checkout("main", tmp_path), attempt.id, 1)
        assert not result.passed
        assert not (tmp_path / "ran.txt").exists()
        assert "not rerun" in result.summary
        async with factory() as session:
            run = await session.scalar(select(ValidationRun).order_by(ValidationRun.id.desc()).limit(1))
            assert run.classification == "REPEAT_PREVENTED"
        plan.metadata_json = {"validation_commands": [f"  '{sys.executable}'   '{script}'  "]}
        result = await pipeline._validate(task, plan, Checkout("main", tmp_path), attempt.id, 2)
        assert not result.passed
        assert not (tmp_path / "ran.txt").exists()
        if change == "source":
            source.write_text("corrected source\n")
        else:
            plan.metadata_json = {"validation_commands": [command + " --diagnostic-mode"]}
        result = await pipeline._validate(task, plan, Checkout("main", tmp_path), attempt.id, 3)
        assert result.passed
        assert (tmp_path / "ran.txt").read_text() == "checked"
    finally:
        await engine.dispose()
