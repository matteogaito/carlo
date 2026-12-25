from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from carlo import macos, worker
from carlo.admin import bootstrap_admin
from carlo.api import create_app
from carlo.config import Settings
from carlo.domain import TaskStage, TaskStatus
from carlo.git import GitWorkspace
from carlo.maintenance import record_startup
from carlo.models import Attempt, Event, ModelProvider, PlanRevision, Project, Task
from carlo.orchestrator import ImplementationPipeline, Orchestrator
from carlo.provider import AgentProfile, PiProvider
from carlo.telegram import format_event
from tests.fakes import FakeProvider, add_managed_profiles, delivery_contract
from tests.test_orchestration import empty_orchestration_store, repository_at
from tests.test_work_package_escalation import package


def test_boot_checks_are_read_only(tmp_path, monkeypatch):
    monkeypatch.setattr(macos.sys, 'platform', 'darwin')
    answers = {
        ('/usr/bin/id', '-Gn'): 'staff _developer',
        ('/usr/sbin/DevToolsSecurity', '-status'): 'Developer mode is currently enabled.',
        ('/usr/bin/automationmodetool',): 'This device requires user authentication to enable Automation Mode.',
        ('/usr/bin/xcode-select', '-p'): str(tmp_path),
    }
    monkeypatch.delenv('DEVELOPER_DIR', raising=False)
    monkeypatch.setattr(macos, '_query', lambda *args: answers[args])
    checks = macos.mac_checks()
    assert checks['developer_mode'] and checks['developer_group']
    assert checks['automation'] is False
    assert 'automationmodetool' in macos.warnings(checks)
    monkeypatch.setattr(macos.sys, 'platform', 'linux')
    assert macos.mac_checks() == {}


def test_only_permission_related_skips_request_intervention():
    macos.check_ui_result([{'skip_reasons': [{'message': 'Test data unavailable'}]}])
    with pytest.raises(macos.InterventionRequired, match='Developer Mode'):
        macos.check_ui_result([{'skip_reasons': [{'message': 'Developer Mode disabled'}]}])


@pytest.mark.parametrize('error', ['CARLO_ADMIN_REQUEST_BLOCKED:security', 'connect ECONNREFUSED 127.0.0.1:11435'])
async def test_pi_permission_or_local_connection_requires_operator(tmp_path, error):
    executable = tmp_path / 'pi'
    executable.write_text(f'#!/bin/sh\necho "{error}" >&2\nexit 1\n')
    executable.chmod(0o755)
    with pytest.raises(macos.InterventionRequired):
        await PiProvider(str(executable), tmp_path / 'sessions').run(
            AgentProfile('implementation', None, None, (), ()), 'run', str(tmp_path), 'TST-1-implementation-1',
        )


async def test_worker_boot_and_xctest_pause_survive_reconnect_and_retry(tmp_path, monkeypatch):
    engine, factory = await empty_orchestration_store()
    async with engine.begin() as connection:
        await connection.execute(text('TRUNCATE users RESTART IDENTITY CASCADE'))
    await bootstrap_admin(factory, 'admin', 'admin-password')
    repo = repository_at(tmp_path / 'repo')
    workspace = GitWorkspace(repo, 'carlo-Dev')
    checkout = await workspace.start('TST-1', 'Parent')
    sha = await workspace.checkpoint(checkout, 'Prepared checkout')
    item = package()
    item['verification']['commands'] = ['true']
    async with factory() as session:
        await add_managed_profiles(session, 'implementation', 'advisor')
        provider = await session.scalar(select(ModelProvider).where(ModelProvider.name == 'Test models').order_by(ModelProvider.id.desc()))
        provider.base_url = 'http://127.0.0.1:11435/v1'
        slug = provider.slug
        project = Project(name='Test', key='TST', repository_path=str(repo))
        parent = Task(id='TST-1', project=project, sequence=1, title='Parent', goal='Delivery',
                      status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        child = Task(id='TST-2', project=project, sequence=2, title='Finish', goal='Verify',
                     parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.VALIDATING,
                     approved_plan_revision=1, branch_name=checkout.branch, worktree_path=str(repo), checkpoint_sha=sha)
        session.add_all([parent, child, Event(task=parent, type='git.task_started', payload={
            'checkpoint': sha, 'branch': checkout.branch, 'path': str(repo),
        }), PlanRevision(task=parent, revision=1, brief_markdown='Brief', plan_markdown='Plan',
                         metadata_json={'validation_commands': ['true'], 'delivery': delivery_contract('true')},
                         approved_at=datetime.now(UTC)),
            PlanRevision(task=child, revision=1, brief_markdown='Brief', plan_markdown='Validate',
                         metadata_json={'implementation_tasks': [item]}, approved_at=datetime.now(UTC))])
        await session.flush()
        session.add(Attempt(task_id=child.id, number=1, instruction='Verify'))
        await session.commit()

    async def offline(host, port):
        assert host == '127.0.0.1' and port == 11435
        raise ConnectionRefusedError()

    with monkeypatch.context() as patch:
        patch.setattr('asyncio.open_connection', offline)
        await record_startup(factory, '/usr/bin/true', checks={'developer_mode': False}, event_type='worker.started')
    fake = FakeProvider('')
    pipeline = ImplementationPipeline(factory, fake, tmp_path / 'artifacts')
    worker = Orchestrator(engine, factory, pipeline.run)
    reports = [{'bundle': 'ui.xcresult', 'passed': 0, 'failed': 0, 'skipped': 1, 'missing': [],
                'requested': True, 'skipped_tests': ['AppUITests/testOpen'], 'skip_reasons': [
                    {'test': 'AppUITests/testOpen', 'file': 'Tests.swift', 'line': 10, 'message': 'UI automation unavailable (accessibility not trusted)'}]}]

    async def results(*args):
        return reports
    monkeypatch.setattr('carlo.orchestrator.read_results', results)
    assert await worker.run_next() == child.id
    assert await worker.run_next() is None
    async with factory() as session:
        event = await session.scalar(select(Event).where(Event.type == 'execution.blocked'))
        assert 'Accessibility' in format_event(event)[0]
        assert format_event(event)[1] == 'blocking'
        assert (await session.get(Task, parent.id)).stage == TaskStage.BLOCKED
    app = create_app(factory, fake, Settings(app_origin='http://test'))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.get('/api/settings/worker-startup')).status_code == 401
        await client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin-password'})
        client.headers['Origin'] = 'http://test'
        startup = (await client.get('/api/settings/worker-startup')).json()
        assert startup['type'] == 'worker.blocked'
        boot = startup['payload']
        assert 'Developer Mode' in boot['mac_warning'] and boot['offline_providers'] == slug
        assert 'Accessibility' in (await client.get('/api/tasks/TST-2')).json()['intervention']
        reports.clear()
        retry = await client.post('/api/tasks/TST-2/retry')
        assert retry.json()['stage'] == 'validating'
        assert await worker.run_next() == child.id
        assert (await client.get('/api/tasks/TST-2')).json()['status'] == 'DONE'
        assert not fake.calls
    await engine.dispose()


async def test_manual_profile_does_not_block_worker_but_missing_pi_does(tmp_path, monkeypatch):
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        await add_managed_profiles(session, 'complete')
        provider = await session.scalar(select(ModelProvider).where(ModelProvider.name == 'Test models').order_by(ModelProvider.id.desc()))
        provider.base_url = 'http://localhost:11437/v1'
        await session.commit()
    connect = AsyncMock(side_effect=ConnectionRefusedError)
    monkeypatch.setattr('asyncio.open_connection', connect)
    report = await record_startup(factory, str(tmp_path / 'absent'), event_type='worker.started')
    assert report['pi_version'] == 'unknown'
    connect.assert_not_awaited()
    await engine.dispose()


async def test_worker_waits_until_all_required_checks_pass(tmp_path, monkeypatch):
    engine, factory = await empty_orchestration_store()
    pi = tmp_path / 'pi'
    pi.write_text('#!/bin/sh\necho 1.0\n')
    pi.chmod(0o755)
    states = iter([False, False, None, True])
    monkeypatch.setattr(worker, 'mac_checks', lambda: {'developer_mode': next(states)})
    monkeypatch.setattr('carlo.maintenance.screen_capture_ready', lambda: False)
    sleep = AsyncMock()
    monkeypatch.setattr(worker.asyncio, 'sleep', sleep)
    await worker.wait_for_worker_ready(factory, str(pi))
    assert [call.args for call in sleep.await_args_list if call.args == (30,)] == [(30,)] * 3
    async with factory() as session:
        events = (await session.scalars(select(Event).order_by(Event.sequence))).all()
        assert [event.type for event in events] == ['worker.blocked', 'worker.blocked', 'worker.started']
        assert format_event(events[0])[1] == 'blocking'
        assert 'Developer Mode' in format_event(events[0])[0]
        assert events[-1].payload['screen_capture_ready'] is False
    await engine.dispose()


async def test_timeout_screenshot_is_private_and_scoped_to_the_task(tmp_path, monkeypatch):
    engine, factory = await empty_orchestration_store()
    async with engine.begin() as connection:
        await connection.execute(text('TRUNCATE users RESTART IDENTITY CASCADE'))
    await bootstrap_admin(factory, 'admin', 'admin-password')
    async with factory() as session:
        project = Project(name='Test', key='TST', repository_path=str(tmp_path))
        parent = Task(id='TST-1', project=project, sequence=1, title='Parent', goal='Delivery')
        child = Task(id='TST-2', project=project, sequence=2, title='Child', goal='Verify',
                     parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        session.add_all([parent, child])
        await session.commit()
    fake = FakeProvider('')
    publish = ImplementationPipeline(factory, fake, tmp_path)._pi_step_handler('TST-2')
    timeout = {'type': 'agent.idle_timeout', 'payload': {'profile': 'advisor', 'timeout_seconds': 600}}
    png = b'\x89PNG\r\n\x1a\nexample'
    def capture(args, **kwargs):
        assert args[:-1] == ['/usr/sbin/screencapture', '-x', '-m', '-t', 'png']
        Path(args[-1]).write_bytes(png)
        return SimpleNamespace(returncode=0)
    with monkeypatch.context() as patch:
        patch.setattr(macos.sys, 'platform', 'darwin')
        patch.setattr(macos, '_owns_console', lambda: True)
        patch.setattr(macos, 'screen_capture_ready', lambda: False)
        patch.setattr(macos.subprocess, 'run', capture)
        await publish(timeout)
        patch.setattr(macos, 'screen_capture_ready', lambda: True)
        await publish(timeout)
        patch.setattr(macos, '_owns_console', lambda: False)
        assert macos.capture_desktop(tmp_path) == {'capture_error': 'console'}

    app = create_app(factory, fake, Settings(app_origin='http://test', artifact_root=str(tmp_path)))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        assert (await client.get('/api/tasks/TST-2/timeouts/2/screenshot')).status_code == 401
        await client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin-password'})
        saved, denied = (await client.get('/api/tasks/TST-1')).json()['idle_timeouts']
        assert denied['payload']['capture_error'] == 'permission'
        url = f"/api/tasks/TST-2/timeouts/{saved['sequence']}/screenshot"
        response = await client.get(url)
        assert response.content == png and 'no-store' in response.headers['cache-control']
        assert (await client.get(url.replace('TST-2', 'TST-1'))).status_code == 404
        image = tmp_path / 'TST-2' / 'timeouts' / saved['payload']['screenshot']
        assert image.stat().st_mode & 0o777 == 0o600
        image.rename(tmp_path / 'other.png')
        image.symlink_to(tmp_path / 'other.png')
        assert (await client.get(url)).status_code == 404
    await engine.dispose()
