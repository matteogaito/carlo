import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from carlo.domain import TaskStage, TaskStatus
from carlo.api import approve_plan_revision
from tests.fakes import delivery_contract
from carlo.models import (
    ActionRun,
    Attempt,
    Base,
    Event,
    NotificationCursor,
    NotificationDelivery,
    PlanRevision,
    Project,
    Task,
    User,
    ValidationRun,
)
from carlo.telegram import (
    TelegramCommandBot,
    TelegramError,
    TelegramNotifier,
    command_loop,
    format_event,
    telegram_enabled,
)


@pytest.mark.asyncio
async def test_command_polling_uses_warning_and_backoff_for_network_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class OfflineBot:
        async def poll_once(self) -> bool:
            raise TelegramError("Telegram request failed")

    delays: list[float] = []

    async def stop_after_two_retries(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr("carlo.telegram.asyncio.sleep", stop_after_two_retries)
    with caplog.at_level(logging.WARNING, logger="carlo.telegram"):
        with pytest.raises(asyncio.CancelledError):
            await command_loop(OfflineBot())  # type: ignore[arg-type]

    assert delays == [2, 4]
    assert [record.levelname for record in caplog.records] == ["WARNING", "WARNING"]
    assert all(record.exc_info is None for record in caplog.records)


class FakeTransport:
    def __init__(self, failures: int = 0, updates: list[dict] | None = None) -> None:
        self.failures = failures
        self.messages: list[tuple[str, str, str]] = []
        self.updates = updates or []
        self.commands: list[dict[str, str]] = []
        self.offsets: list[int] = []

    async def send(self, token: str, chat_id: str, message: str) -> None:
        if self.failures:
            self.failures -= 1
            raise RuntimeError("telegram unavailable")
        self.messages.append((token, chat_id, message))

    async def set_commands(
        self, token: str, commands: list[dict[str, str]]
    ) -> None:
        self.commands = commands

    async def get_updates(
        self, token: str, offset: int, timeout: int
    ) -> list[dict]:
        self.offsets.append(offset)
        return [update for update in self.updates if update["update_id"] >= offset]


@pytest.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE notification_deliveries, notification_cursors, login_failures, "
                "user_sessions, project_memberships, users, events, validation_runs, "
                "escalations, attempts, plan_revisions, tasks, projects, agent_profiles "
                "RESTART IDENTITY CASCADE"
            )
        )
    result = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield result
    await engine.dispose()


async def add_event(
    factory: async_sessionmaker[AsyncSession],
    event_type: str,
    task_id: str | None = None,
    payload: dict | None = None,
) -> Event:
    async with factory() as session:
        event = Event(type=event_type, task_id=task_id, payload=payload or {"revision": 2})
        session.add(event)
        await session.commit()
        await session.refresh(event)
        return event


def test_format_includes_task_and_severity() -> None:
    event = Event(type="planning.completed", task_id="CAR-7", payload={"revision": 2})

    message, severity = format_event(event)

    assert severity == "info"
    assert "CAR-7" in message
    assert "Plan completed" in message
    assert "revision: 2" in message


def test_format_links_directly_to_the_task() -> None:
    event = Event(type="execution.failed", task_id="PHOTO-87", payload={"outcome": "failed"})

    message, _ = format_event(event, "https://carlo.example")

    assert message.endswith("Open task: https://carlo.example/?task=PHOTO-87")


def test_planning_failure_only_includes_the_short_error() -> None:
    event = Event(
        type="planning.failed",
        task_id="CAR-7",
        payload={"error": "Pi event exceeded 4 MiB", "internal": "noisy detail"},
    )

    message, severity = format_event(event)

    assert severity == "blocking"
    assert "error: Pi event exceeded 4 MiB" in message
    assert "internal" not in message
    assert "noisy detail" not in message


@pytest.mark.parametrize(
    "event_type",
    [
        "planning.failed",
        "planning.question",
        "execution.blocked",
        "execution.failed",
        "execution.interrupted",
        "escalation.completed",
    ],
)
def test_failure_and_blocked_events_are_blocking(event_type: str) -> None:
    assert format_event(Event(type=event_type, payload={}))[1] == "blocking"


def test_missing_placeholders_disable_telegram() -> None:
    assert not telegram_enabled("CHANGE_ME", "123")
    assert not telegram_enabled("token", "CHANGE_ME")
    assert telegram_enabled("token", "123")


@pytest.mark.asyncio
async def test_status_command_is_private_reports_work_and_persists_offset(factory) -> None:
    async with factory() as session:
        project = Project(name="ECADMO", key="ECA", repository_path="/tmp/ecadmo")
        user = User(username="admin", password_hash="unused", role="admin")
        session.add_all([project, user])
        await session.flush()
        session.add_all(
            [
                Task(
                    id="ECA-1",
                    project_id=project.id,
                    sequence=1,
                    title="Marketplace integration",
                    goal="Implement it",
                    status=TaskStatus.IN_PROGRESS,
                    stage=TaskStage.IMPLEMENTING,
                ),
                Task(
                    id="ECA-2",
                    project_id=project.id,
                    sequence=2,
                    title="Plan next feature",
                    goal="Plan it",
                    status=TaskStatus.NOT_READY,
                    stage=TaskStage.PLANNING,
                ),
                Task(
                    id="ECA-3",
                    project_id=project.id,
                    sequence=3,
                    title="Queued work",
                    goal="Do it",
                    status=TaskStatus.READY,
                    stage=TaskStage.QUEUED,
                ),
                Task(
                    id="ECA-4",
                    project_id=project.id,
                    sequence=4,
                    title="Superseded work",
                    goal="Historical task",
                    status=TaskStatus.READY,
                    stage=TaskStage.QUEUED,
                    superseded_at=datetime.now(UTC),
                ),
                ActionRun(
                    project_id=project.id,
                    requested_by_id=user.id,
                    action_key="deploy-dev",
                    action_name="Deploy to Dev",
                    definition={},
                    runner_name="local",
                    status="running",
                    internal_stage="executing",
                    commit_sha="a" * 40,
                    artifact_path="/tmp/action.log",
                    current_step=2,
                ),
            ]
        )
        await session.commit()

    transport = FakeTransport(
        updates=[
            {"update_id": 10, "message": {"chat": {"id": 999}, "text": "/status"}},
            {"update_id": 11, "message": {"chat": {"id": 123}, "text": "/status"}},
        ]
    )
    bot = TelegramCommandBot(factory, transport, "token", "123")

    assert await bot.poll_once() is True
    assert transport.commands == [
        {"command": "status", "description": "Show what CARLO is doing"}
    ]
    assert len(transport.messages) == 1
    message = transport.messages[0][2]
    assert "ECA-1 — implementing" in message
    assert "Deploy to Dev #1 — executing, step 2" in message
    assert "ECA-2 — planning" in message
    assert "Ready queue: 1" in message
    async with factory() as session:
        cursor = await session.get(NotificationCursor, "telegram-inbound:123")
    assert cursor is not None
    assert cursor.last_sequence == 11

    assert await bot.poll_once() is False
    assert len(transport.messages) == 1


@pytest.mark.asyncio
async def test_delivery_skips_history_and_is_not_duplicated_after_restart(factory) -> None:
    old = await add_event(factory, "task.created")
    transport = FakeTransport()
    notifier = TelegramNotifier(factory, transport, "token", "123", "all")

    await notifier.initialize_cursor()
    async with factory() as session:
        cursor = await session.get(NotificationCursor, "telegram:123")
        assert cursor is not None
        assert cursor.last_sequence == old.sequence

    current = await add_event(factory, "planning.completed")
    assert await notifier.deliver_next() is True
    assert len(transport.messages) == 1
    assert "Plan completed" in transport.messages[0][2]

    restarted = TelegramNotifier(factory, transport, "token", "123", "all")
    assert await restarted.deliver_next() is False
    assert len(transport.messages) == 1
    async with factory() as session:
        delivery = await session.scalar(
            select(NotificationDelivery).where(
                NotificationDelivery.event_sequence == current.sequence
            )
        )
        assert delivery is not None
        assert delivery.status == "sent"


@pytest.mark.asyncio
@pytest.mark.parametrize("with_validation", [True, False])
async def test_failed_notification_uses_evidence_from_its_own_attempt(factory, with_validation) -> None:
    async with factory() as session:
        project = Project(name="CARLO", key="CAR", repository_path="/tmp/carlo")
        session.add(Task(id="CAR-7", project=project, sequence=7, title="Test", goal="Verify"))
        await session.commit()

    await add_event(factory, "escalation.human_required", "CAR-7", {"reason": "Old unrelated detail"})
    await add_event(factory, "implementation.attempt_started", "CAR-7", {"attempt": 11})
    if with_validation:
        await add_event(factory, "validation.completed", "CAR-7", {
            "exit_code": 65, "command": "xcodebuild --some-private-option",
            "test_results": [{"failures": [{
                "test": "NotebookUITests.testLaunch()",
                "message": "Failed to activate application (current state: Running Background)",
            }]}],
        })
    await add_event(factory, "execution.retry_limit_reached", "CAR-7", {
        "reason": "Advisor consultation limit reached (2/2).",
    })
    transport = FakeTransport()
    notifier = TelegramNotifier(factory, transport, "token", "123", "blocking", app_origin="http://test")
    await notifier.initialize_cursor()
    await add_event(factory, "execution.failed", "CAR-7", {"outcome": "failed"})
    assert await notifier.deliver_next()
    message = transport.messages[0][2]
    assert "Execution failed" in message
    assert ("Running Background" in message) is with_validation
    assert "Advisor consultation limit reached (2/2)." in message
    assert "Old unrelated detail" not in message and "--some-private-option" not in message
    assert message.endswith("http://test/?task=CAR-7")


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [TaskStage.IMPLEMENTING, TaskStage.VALIDATING])
async def test_hourly_progress_reports_active_work_and_survives_restart(factory, stage) -> None:
    now = datetime.now(UTC)
    started_at = now - timedelta(hours=1)
    command_at = now - timedelta(minutes=11)
    async with factory() as session:
        project = Project(name="CARLO", key="CAR", repository_path="/tmp/carlo")
        session.add(project)
        await session.flush()
        task = Task(
            id="CAR-7", project_id=project.id, sequence=7, title="Run checks", goal="Test it",
            status=TaskStatus.IN_PROGRESS, stage=stage, approved_plan_revision=1,
        )
        session.add(task)
        await session.flush()
        session.add_all([
            PlanRevision(
                task=task, revision=1, brief_markdown="Brief", plan_markdown="Plan",
                metadata_json={"technical_packages": [{}, {}, {}], "technical_package_index": 1},
            ),
            Attempt(task_id=task.id, number=1, outcome="verified", checkpoint_sha="a" * 40,
                    instruction="Implement step 1", created_at=started_at),
            Attempt(task_id=task.id, number=2, outcome="running", checkpoint_sha="b" * 40,
                    instruction="Implement step 2", created_at=command_at),
            Event(task=task, type="execution.started", created_at=started_at),
            Event(task=task, type="recovery.resumed", created_at=now - timedelta(minutes=20)),
            ValidationRun(task_id=task.id, command="make test", exit_code=0, classification="PASSED",
                          summary="passed", updated_at=command_at),
            ValidationRun(task_id=task.id, command="make test", exit_code=1, classification="FAILED",
                          summary="failed", updated_at=command_at),
        ])
        if stage == TaskStage.VALIDATING:
            session.add(ValidationRun(
                task_id=task.id, command='TMPDIR="/path with a space" xcodebuild test --private-argument',
                classification="RUNNING",
                summary="running", created_at=command_at,
            ))
        else:
            session.add_all([
                Event(task=task, type="execution.command_started", created_at=command_at,
                      payload={"command": "xcodebuild test --private-argument", "pid": 101, "owner_pid": 100}),
                Event(task=task, type="execution.command_started", created_at=command_at,
                      payload={"command": "npm test", "pid": 102, "owner_pid": 100}),
                Event(task=task, type="execution.command_timed_out", created_at=now - timedelta(minutes=1),
                      payload={"pid": 102, "owner_pid": 100}),
            ])
        await session.commit()

    transport = FakeTransport()
    notifier = TelegramNotifier(factory, transport, "token", "123", "blocking", app_origin="https://carlo.example")
    await notifier.initialize_cursor()
    assert not await notifier.queue_heartbeat("CAR-7", now - timedelta(seconds=1))
    assert await notifier.queue_heartbeat("CAR-7", now)
    assert await notifier.deliver_next()
    message = transport.messages[0][2]
    assert "CAR-7 — Hourly progress" in message
    assert "Attempt #2 · Step 2/3" in message
    assert "Verified checkpoint: aaaaaaaa" in message
    assert "New checks: 1 passed, 1 failed" in message
    assert "Running xcodebuild · 11 min elapsed" in message
    assert "private-argument" not in message
    assert "path with a space" not in message
    assert message.endswith("Open task: https://carlo.example/?task=CAR-7")

    restarted = TelegramNotifier(factory, transport, "token", "123", "blocking")
    assert not await restarted.queue_heartbeat("CAR-7", now + timedelta(minutes=59))
    assert await restarted.queue_heartbeat("CAR-7", now + timedelta(hours=1))
    async with factory() as session:
        task = await session.get(Task, "CAR-7")
        task.stage = TaskStage.BLOCKED
        await session.commit()
    assert await restarted.deliver_next()
    assert not await restarted.queue_heartbeat("CAR-7", now + timedelta(hours=2))
    assert len(transport.messages) == 1


@pytest.mark.asyncio
async def test_all_level_skips_internal_planning_activity(factory) -> None:
    transport = FakeTransport()
    notifier = TelegramNotifier(factory, transport, "token", "123", "all")
    await notifier.initialize_cursor()
    started = await add_event(factory, "planning.tool.started")
    completed = await add_event(factory, "planning.tool.completed")
    await add_event(factory, "planning.completed")

    assert await notifier.deliver_next() is True
    assert await notifier.deliver_next() is True
    assert await notifier.deliver_next() is True
    assert len(transport.messages) == 1
    assert "Plan completed" in transport.messages[0][2]
    async with factory() as session:
        deliveries = (
            await session.scalars(
                select(NotificationDelivery)
                .where(
                    NotificationDelivery.event_sequence.in_(
                        (started.sequence, completed.sequence)
                    )
                )
                .order_by(NotificationDelivery.event_sequence)
            )
        ).all()
        assert [delivery.status for delivery in deliveries] == ["skipped", "skipped"]


@pytest.mark.asyncio
async def test_plan_approval_sends_one_summary_for_54_created_tasks(factory) -> None:
    transport = FakeTransport()
    notifier = TelegramNotifier(factory, transport, "token", "123", "all")
    await notifier.initialize_cursor()
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path="/tmp/repo", next_task_sequence=2)
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.NOT_READY, stage=TaskStage.AWAITING_APPROVAL)
        plan = PlanRevision(task=parent, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={
            "delivery": delivery_contract("true"), "validation_commands": ["true"],
            "implementation_tasks": [
                {"id": f"feature-{position}", "title": f"Feature {position}", "position": position, "objective": "Implement feature", "done_when": ["Checks pass"]}
                for position in range(54)
            ],
        })
        session.add_all([project, parent, plan])
        await session.flush()
        children = await approve_plan_revision(session, parent, plan)
        await session.commit()
        child_id = children[0].id
        assert len(children) == 54
        # Half the queued approvals mimic events written before the upgrade.
        approvals = (await session.scalars(select(Event).where(
            Event.type == "plan.approved", Event.task_id != parent.id,
        ))).all()
        for event in approvals[::2]:
            event.payload = {"revision": 1}
        await session.commit()

    while await notifier.deliver_next():
        pass
    assert len(transport.messages) == 1
    assert "TST-1" in transport.messages[0][2]
    assert "Plan approved, 54 tasks created" in transport.messages[0][2]
    async with factory() as session:
        deliveries = (await session.scalars(select(NotificationDelivery))).all()
        assert sum(delivery.status == "sent" for delivery in deliveries) == 1
        assert sum(delivery.status == "skipped" for delivery in deliveries) == 109

    restarted = TelegramNotifier(factory, transport, "token", "123", "all")
    assert await restarted.deliver_next() is False
    await add_event(factory, "execution.started", task_id=child_id)
    await add_event(factory, "task.created", payload={"source": "web"})
    await add_event(factory, "plan.approved", task_id=child_id, payload={"revision": 2})
    assert await restarted.deliver_next() is True
    assert await restarted.deliver_next() is True
    assert await restarted.deliver_next() is True
    assert len(transport.messages) == 4


@pytest.mark.asyncio
async def test_blocking_level_skips_info_and_sends_blocker(factory) -> None:
    transport = FakeTransport()
    notifier = TelegramNotifier(factory, transport, "token", "123", "blocking")
    await notifier.initialize_cursor()
    await add_event(factory, "planning.completed")
    await add_event(factory, "execution.failed")

    assert await notifier.deliver_next() is True
    assert transport.messages == []
    assert await notifier.deliver_next() is True
    assert len(transport.messages) == 1
    assert "BLOCKING" in transport.messages[0][2]


@pytest.mark.asyncio
async def test_explicit_system_notifications_ignore_blocking_filter(factory) -> None:
    transport = FakeTransport()
    notifier = TelegramNotifier(factory, transport, "token", "123", "blocking")
    await notifier.initialize_cursor()
    await add_event(factory, "system.started")
    await add_event(factory, "worker.started")
    await add_event(factory, "pi.update_completed")
    await add_event(
        factory,
        "pi.resources_updated",
        payload={"summary": "superpowers@abc1234, frontend-design@def5678"},
    )
    await add_event(
        factory,
        "pi.packages_update_completed",
        payload={"summary": "1 updated · 1 unchanged · 0 failed"},
    )

    assert await notifier.deliver_next() is True
    assert await notifier.deliver_next() is True
    assert await notifier.deliver_next() is True
    assert await notifier.deliver_next() is True
    assert await notifier.deliver_next() is True
    assert len(transport.messages) == 5
    assert "CARLO — API server started (web interface)" in transport.messages[0][2]
    assert "CARLO — Task worker started (background execution)" in transport.messages[1][2]
    assert "Pi weekly update completed" in transport.messages[2][2]
    assert "Pi skills updated" in transport.messages[3][2]
    assert "superpowers@abc1234" in transport.messages[3][2]
    assert "Pi packages updated" in transport.messages[4][2]


@pytest.mark.asyncio
async def test_failure_retries_then_abandons_without_blocking_later_events(factory) -> None:
    transport = FakeTransport(failures=2)
    notifier = TelegramNotifier(
        factory,
        transport,
        "token",
        "123",
        "all",
        max_attempts=2,
        retry_seconds=0,
    )
    await notifier.initialize_cursor()
    failed = await add_event(factory, "execution.failed")
    later = await add_event(factory, "execution.completed")

    assert await notifier.deliver_next() is True
    assert await notifier.deliver_next() is True
    assert await notifier.deliver_next() is True
    assert len(transport.messages) == 1
    assert "Task completed" in transport.messages[0][2]

    async with factory() as session:
        deliveries = (
            await session.scalars(
                select(NotificationDelivery).order_by(
                    NotificationDelivery.event_sequence
                )
            )
        ).all()
        assert [(item.event_sequence, item.status) for item in deliveries] == [
            (failed.sequence, "abandoned"),
            (later.sequence, "sent"),
        ]
