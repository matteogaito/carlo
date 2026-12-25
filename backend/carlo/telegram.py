import asyncio
import json
import logging
import shlex
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import PurePath
from typing import Any, Protocol

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from .domain import TaskStage, TaskStatus
from .models import (
    ActionRun, Attempt, Event, NotificationCursor, NotificationDelivery, PlanRevision,
    Task, ValidationRun,
)

logger = logging.getLogger("carlo.telegram")
HEARTBEAT = "execution.heartbeat"
HEARTBEAT_INTERVAL = timedelta(hours=1)
RUN_START_EVENTS = (
    "execution.started", "task.retry.started", "task.rework.started",
    "task.technical_replan.requested",
)
COMMAND_NAMES = frozenset({
    "cargo", "cmake", "docker", "docker-compose", "git", "go", "gradle", "make",
    "mvn", "node", "npm", "pnpm", "pytest", "python", "python3", "swift", "uv",
    "xcodebuild", "yarn",
})

LABELS = {
    "task.created": "Task created",
    "planning.started": "Planning started",
    "planning.completed": "Plan completed",
    "planning.failed": "Planning failed",
    "planning.question": "Planner question needs an answer",
    "plan.approved": "Plan approved",
    "execution.started": "Execution started",
    HEARTBEAT: "Hourly progress",
    "execution.completed": "Task completed",
    "execution.blocked": "Execution blocked",
    "execution.failed": "Execution failed",
    "execution.interrupted": "Execution interrupted",
    "escalation.completed": "Escalation completed",
    "plan.amendment_proposed": "Plan amendment needs approval",
    "plan.validation_amendment_approved": "Validation amendment approved",
    "system.started": "API server started (web interface)",
    "worker.blocked": "Worker blocked at startup. Retrying in 30 seconds.",
    "worker.started": "Task worker started (background execution)",
    "pi.update_completed": "Pi weekly update completed",
    "pi.update_failed": "Pi weekly update failed",
    "pi.resources_updated": "Pi skills updated",
    "pi.resources_update_failed": "Pi skills update failed",
    "pi.packages_update_completed": "Pi packages updated",
}
NOTIFY_EVENTS = frozenset(LABELS)
DETAIL_FIELDS = {
    "planning.completed": ("revision",),
    "planning.failed": ("error",),
    "planning.question": ("text",),
    "execution.blocked": ("outcome", "reason", "error", "stop"),
    "execution.failed": ("outcome", "reason", "error", "stop"),
    "execution.interrupted": ("interruption", "limit", "error"),
    "plan.amendment_proposed": ("summary", "reason"),
    "plan.validation_amendment_approved": ("revision", "child_id", "reason"),
    "system.started": ("hostname", "pi_version"),
    "worker.started": ("hostname", "pi_version"),
    "worker.blocked": ("hostname", "pi_version", "mac_warning", "offline_providers"),
    "pi.update_completed": ("version", "previous_version"),
    "pi.update_failed": ("error", "exit_code"),
    "pi.resources_updated": ("summary",),
    "pi.resources_update_failed": ("error",),
    "pi.packages_update_completed": ("summary", "updated", "unchanged", "failed"),
}
ALWAYS_NOTIFY_EVENTS = {
    HEARTBEAT,
    "plan.validation_amendment_approved",
    "system.started",
    "worker.started",
    "pi.update_completed",
    "pi.update_failed",
    "pi.resources_updated",
    "pi.resources_update_failed",
    "pi.packages_update_completed",
}
BLOCKING_EVENTS = {
    "planning.failed",
    "planning.question",
    "execution.blocked",
    "execution.failed",
    "execution.interrupted",
    "escalation.completed",
    "plan.amendment_proposed",
}


class TelegramError(Exception):
    pass


class TelegramSender(Protocol):
    async def send(self, token: str, chat_id: str, message: str) -> None: ...


class TelegramTransport:
    async def send(self, token: str, chat_id: str, message: str) -> None:
        await self._request(token, "sendMessage", {"chat_id": chat_id, "text": message})

    async def set_commands(
        self, token: str, commands: list[dict[str, str]]
    ) -> None:
        await self._request(token, "setMyCommands", {"commands": commands})

    async def get_updates(
        self, token: str, offset: int, timeout: int
    ) -> list[dict[str, Any]]:
        result = await self._request(
            token, "getUpdates", {"offset": offset, "timeout": timeout}, timeout + 5
        )
        return result if isinstance(result, list) else []

    async def _request(
        self,
        token: str,
        method: str,
        payload: dict[str, Any],
        timeout: int = 10,
    ) -> Any:
        body = json.dumps(payload).encode()
        request = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/{method}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            return await asyncio.to_thread(_send_request, request, timeout)
        except urllib.error.HTTPError as error:
            raise TelegramError(f"Telegram returned HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, ValueError):
            raise TelegramError("Telegram request failed") from None


def _send_request(request: urllib.request.Request, timeout: int) -> Any:
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read())
    if not payload.get("ok"):
        raise ValueError("Telegram rejected the message")
    return payload.get("result")


def telegram_enabled(token: str, chat_id: str) -> bool:
    return bool(
        token
        and chat_id
        and not token.upper().startswith("CHANGE_ME")
        and not chat_id.upper().startswith("CHANGE_ME")
    )


def format_event(event: Event, app_origin: str = "", *, details: dict[str, str] | None = None) -> tuple[str, str]:
    severity = (
        "blocking"
        if event.type in BLOCKING_EVENTS
        or event.type.endswith((".failed", ".blocked", ".interrupted"))
        else "info"
    )
    label = LABELS.get(event.type, event.type.replace(".", " ").capitalize())
    if event.type == "plan.approved" and "tasks_created" in event.payload:
        label += f", {event.payload['tasks_created']} tasks created"
    identity = event.task_id or "CARLO"
    lines = [f"[{severity.upper()}] {identity} — {label}"]
    if event.type == HEARTBEAT:
        lines.extend(event.payload["lines"])
    payload = {**event.payload, **(details or {})}
    for key in DETAIL_FIELDS.get(event.type, ()):
        value = payload.get(key)
        if value is None:
            continue
        rendered = str(value).replace("\n", " ")[:240]
        lines.append(f"{key}: {rendered}")
    if event.task_id and app_origin:
        task_id = urllib.parse.quote(event.task_id, safe="")
        lines.append(f"Open task: {app_origin.rstrip('/')}/?task={task_id}")
    return "\n".join(lines)[:3900], severity


def _working(task: Task | None) -> bool:
    return (
        task is not None and task.status == TaskStatus.IN_PROGRESS
        and task.stage != TaskStage.BLOCKED and task.superseded_at is None
    )


def _elapsed(since: datetime, now: datetime) -> str:
    minutes = (now - since) // timedelta(minutes=1)
    return f"{minutes} min" if minutes > 0 else "less than a minute"


def _command_name(command: str) -> str:
    words = shlex.shlex(command, posix=True)
    words.whitespace_split = True
    try:
        for word in words:
            key, equals, _ = word.partition("=")
            if equals and key.isidentifier():
                continue
            executable = PurePath(word).name
            if executable in COMMAND_NAMES:
                return executable
            break
    except ValueError:
        pass
    return "shell command"


def _validation_failure_reason(payload: dict[str, Any]) -> str:
    failures = [
        failure for report in payload.get("test_results") or []
        if isinstance(report, dict)
        for failure in report.get("failures") or []
        if isinstance(failure, dict)
    ]
    if failures and all(
        "Failed to activate application" in str(failure.get("message", ""))
        and "Running Background" in str(failure.get("message", ""))
        for failure in failures
    ):
        return "XCTest could not bring the app to the foreground (Running Background)."
    if failures and failures[0].get("test"):
        return f"XCTest failed in {failures[0]['test']}."
    command = _command_name(str(payload.get("command") or ""))
    classification = payload.get("classification")
    if classification == "TIMED_OUT":
        return f"The {command} validation timed out."
    if classification == "REPEAT_PREVENTED":
        return f"The {command} validation was skipped after an earlier timeout on the same checkout."
    if classification == "TESTS_SKIPPED":
        return f"The {command} validation did not run its required tests."
    return f"The {command} validation failed with exit code {payload['exit_code']}."


async def _failure_details(session: AsyncSession, event: Event) -> dict[str, str]:
    if event.type not in {"execution.failed", "execution.blocked"} or not event.task_id:
        return {}
    if event.payload.get("reason") or event.payload.get("error"):
        return {}
    start = await session.scalar(select(func.max(Event.sequence)).where(
        Event.task_id == event.task_id, Event.sequence < event.sequence,
        Event.type.in_((*RUN_START_EVENTS, "implementation.attempt_started", "execution.failed", "execution.blocked")),
    ))
    evidence = (await session.scalars(select(Event).where(
        Event.task_id == event.task_id, Event.sequence > (start or 0), Event.sequence < event.sequence,
        Event.type.in_((
            "validation.completed", "execution.retry_limit_reached", "escalation.human_required",
            "execution.interrupted", "execution.context_limit", "planning.technical.failed",
        )),
        or_(Event.type != "validation.completed", Event.payload["exit_code"].astext != "0"),
    ).order_by(Event.sequence.desc()).limit(12))).all()
    details: dict[str, str] = {}
    for item in evidence:
        if item.type == "execution.retry_limit_reached":
            if reason := item.payload.get("reason"):
                details.setdefault("stop", reason)
        elif "reason" not in details:
            reason = (
                _validation_failure_reason(item.payload) if item.type == "validation.completed"
                else item.payload.get("reason") or item.payload.get("error")
            )
            if reason:
                details["reason"] = reason
    return details


async def _running_command(
    session: AsyncSession, task: Task, attempt: Attempt | None,
) -> tuple[str, datetime] | None:
    active_since = await session.scalar(select(func.max(Event.created_at)).where(
        Event.task_id == task.id, Event.type.in_((*RUN_START_EVENTS, "recovery.resumed")),
    )) or task.created_at
    if task.stage == TaskStage.VALIDATING:
        run = await session.scalar(select(ValidationRun).where(
            ValidationRun.task_id == task.id, ValidationRun.classification == "RUNNING",
            ValidationRun.created_at >= active_since,
        ).order_by(ValidationRun.id.desc()).limit(1))
        if run:
            return run.command, run.created_at

    ended = aliased(Event)
    started = await session.scalar(select(Event).where(
        Event.task_id == task.id, Event.type == "execution.command_started",
        Event.created_at >= max(active_since, attempt.created_at if attempt else active_since),
        Event.payload["background"].astext.is_distinct_from("true"),
        ~select(ended.sequence).where(
            ended.task_id == task.id, ended.sequence > Event.sequence,
            ended.type.in_((
                "execution.command_finished", "execution.command_interrupted", "execution.command_timed_out",
            )),
            ended.payload["pid"].astext == Event.payload["pid"].astext,
            ended.payload["owner_pid"].astext == Event.payload["owner_pid"].astext,
        ).exists(),
    ).order_by(Event.sequence.desc()).limit(1))
    if started:
        return started.payload.get("command", ""), started.created_at
    return None


class TelegramNotifier:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        transport: TelegramSender,
        token: str,
        chat_id: str,
        level: str,
        *,
        app_origin: str = "",
        max_attempts: int = 5,
        retry_seconds: int = 5,
    ) -> None:
        self.session_factory = session_factory
        self.transport = transport
        self.token = token
        self.chat_id = chat_id
        self.level = level
        self.app_origin = app_origin
        self.max_attempts = max_attempts
        self.retry_seconds = retry_seconds
        self.destination = f"telegram:{chat_id}"

    async def initialize_cursor(self) -> None:
        async with self.session_factory() as session:
            sequence = await session.scalar(select(func.max(Event.sequence)))
            await session.execute(
                insert(NotificationCursor)
                .values(
                    destination=self.destination, last_sequence=int(sequence or 0)
                )
                .on_conflict_do_nothing(index_elements=["destination"])
            )
            await session.commit()

    async def queue_heartbeat(self, task_id: str, now: datetime | None = None) -> bool:
        now = now or datetime.now(UTC)
        async with self.session_factory() as session:
            cursor = await session.get(NotificationCursor, self.destination, with_for_update=True)
            task = await session.get(Task, task_id)
            if cursor is None or task is None or not _working(task):
                return False
            since = await session.scalar(select(func.max(Event.created_at)).where(
                Event.task_id == task_id, Event.type.in_((*RUN_START_EVENTS, HEARTBEAT)),
            )) or task.updated_at
            if now - since < HEARTBEAT_INTERVAL:
                return False

            attempt = await session.scalar(select(Attempt).where(
                Attempt.task_id == task_id,
            ).order_by(Attempt.number.desc()).limit(1))
            plan = await session.scalar(select(PlanRevision).where(
                PlanRevision.task_id == task_id, PlanRevision.revision == task.approved_plan_revision,
            ))
            phase = task.stage.value.replace("_", " ").capitalize()
            progress = [f"Attempt #{attempt.number}"] if attempt else []
            packages = plan.metadata_json.get("technical_packages") if plan else None
            if packages:
                index = plan.metadata_json.get("technical_package_index", 0)
                progress.append(f"Step {index + 1}/{len(packages)}")
            lines = [" · ".join([*progress, phase])]

            checkpoint = await session.scalar(select(Attempt.checkpoint_sha).where(
                Attempt.task_id == task_id, Attempt.outcome == "verified",
                Attempt.checkpoint_sha.is_not(None),
            ).order_by(Attempt.number.desc()).limit(1))
            if checkpoint:
                lines.append(f"Verified checkpoint: {checkpoint[:8]}")
            passed, failed = (await session.execute(select(
                func.count().filter(ValidationRun.exit_code == 0),
                func.count().filter(ValidationRun.exit_code != 0),
            ).where(
                ValidationRun.task_id == task_id, ValidationRun.updated_at > since,
                ValidationRun.classification.not_in(("CANCELLED", "REPEAT_PREVENTED")),
            ))).one()
            if passed or failed:
                lines.append(f"New checks: {passed} passed, {failed} failed")
            else:
                lines.append("No new validation results")

            command = await _running_command(session, task, attempt)
            if command:
                raw, started_at = command
                lines.append(f"Running {_command_name(raw)} · {_elapsed(started_at, now)} elapsed")
            last_event = await session.scalar(select(func.max(Event.created_at)).where(
                Event.task_id == task_id, Event.type != HEARTBEAT,
            ))
            if last_event is not None:
                lines.append(f"Last activity: {_elapsed(last_event, now)} ago")

            session.add(Event(task_id=task_id, type=HEARTBEAT, payload={"lines": lines}, created_at=now))
            await session.commit()
            return True

    async def deliver_next(self) -> bool:
        await self.initialize_cursor()
        now = datetime.now(UTC)
        async with self.session_factory() as session:
            cursor = await session.scalar(
                select(NotificationCursor)
                .where(NotificationCursor.destination == self.destination)
                .with_for_update()
            )
            if cursor is None:
                return False
            event = await session.scalar(
                select(Event)
                .where(Event.sequence > cursor.last_sequence)
                .order_by(Event.sequence)
                .limit(1)
            )
            if event is None:
                return False
            delivery = await session.scalar(
                select(NotificationDelivery).where(
                    NotificationDelivery.event_sequence == event.sequence,
                    NotificationDelivery.destination == self.destination,
                )
            )
            if delivery is None:
                delivery = NotificationDelivery(
                    event_sequence=event.sequence,
                    destination=self.destination,
                )
                session.add(delivery)
                await session.flush()
            if delivery.status in {"sent", "skipped", "abandoned"}:
                cursor.last_sequence = event.sequence
                await session.commit()
                return True
            if delivery.next_attempt_at is not None and delivery.next_attempt_at > now:
                return False

            automatic_child_event = (
                event.type in {"task.created", "plan.approved"}
                and event.payload.get("source") == "plan"
            )
            if (
                event.type == "plan.approved"
                and "source" not in event.payload
                and "tasks_created" not in event.payload
                and event.payload.get("revision") == 1
                and event.task_id is not None
            ):
                # Pending approvals written before child events carried their source.
                task = await session.get(Task, event.task_id)
                automatic_child_event = (
                    task is not None and task.parent_task_id is not None
                    and task.created_source == "plan"
                )
            stale_heartbeat = event.type == HEARTBEAT and (
                now - event.created_at >= HEARTBEAT_INTERVAL
                or not _working(await session.get(Task, event.task_id))
            )
            if event.type not in NOTIFY_EVENTS or automatic_child_event or stale_heartbeat:
                delivery.status = "skipped"
                cursor.last_sequence = event.sequence
                await session.commit()
                return True

            details = await _failure_details(session, event)
            message, severity = format_event(event, self.app_origin, details=details)
            if (
                self.level == "blocking"
                and severity != "blocking"
                and event.type not in ALWAYS_NOTIFY_EVENTS
            ):
                delivery.status = "skipped"
                cursor.last_sequence = event.sequence
                await session.commit()
                return True

            try:
                await self.transport.send(self.token, self.chat_id, message)
            except Exception as error:
                delivery.attempts += 1
                delivery.last_error = str(error).replace(self.token, "<redacted>")[:500]
                if delivery.attempts >= self.max_attempts:
                    delivery.status = "abandoned"
                    cursor.last_sequence = event.sequence
                else:
                    delivery.status = "pending"
                    delivery.next_attempt_at = now + timedelta(
                        seconds=self.retry_seconds * 2 ** (delivery.attempts - 1)
                    )
                await session.commit()
                return True

            delivery.attempts += 1
            delivery.status = "sent"
            delivery.next_attempt_at = None
            delivery.last_error = None
            cursor.last_sequence = event.sequence
            await session.commit()
            return True


class TelegramCommandTransport(TelegramSender, Protocol):
    async def set_commands(
        self, token: str, commands: list[dict[str, str]]
    ) -> None: ...

    async def get_updates(
        self, token: str, offset: int, timeout: int
    ) -> list[dict[str, Any]]: ...


class TelegramCommandBot:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        transport: TelegramCommandTransport,
        token: str,
        chat_id: str,
    ) -> None:
        self.session_factory = session_factory
        self.transport = transport
        self.token = token
        self.chat_id = chat_id
        self.destination = f"telegram-inbound:{chat_id}"
        self.initialized = False

    async def initialize(self) -> None:
        if self.initialized:
            return
        await self.transport.set_commands(
            self.token,
            [{"command": "status", "description": "Show what CARLO is doing"}],
        )
        async with self.session_factory() as session:
            await session.execute(
                insert(NotificationCursor)
                .values(destination=self.destination, last_sequence=0)
                .on_conflict_do_nothing(index_elements=["destination"])
            )
            await session.commit()
        self.initialized = True

    async def poll_once(self) -> bool:
        await self.initialize()
        async with self.session_factory() as session:
            cursor = await session.get(NotificationCursor, self.destination)
            offset = (cursor.last_sequence if cursor else 0) + 1
        updates = await self.transport.get_updates(self.token, offset, 25)
        if not updates:
            return False
        for update in sorted(updates, key=lambda item: int(item.get("update_id", 0))):
            update_id = int(update.get("update_id", 0))
            message = update.get("message") or {}
            chat_id = str((message.get("chat") or {}).get("id", ""))
            text = message.get("text", "")
            if chat_id == self.chat_id and _command(text) == "/status":
                await self.transport.send(
                    self.token, self.chat_id, await _status_message(self.session_factory)
                )
            async with self.session_factory() as session:
                cursor = await session.get(NotificationCursor, self.destination)
                if cursor is not None and update_id > cursor.last_sequence:
                    cursor.last_sequence = update_id
                    await session.commit()
        return True


def _command(text: Any) -> str:
    if not isinstance(text, str) or not text:
        return ""
    return text.split(maxsplit=1)[0].split("@", 1)[0].lower()


async def _status_message(
    factory: async_sessionmaker[AsyncSession],
) -> str:
    async with factory() as session:
        implementation = await session.scalar(
            select(Task)
            .where(
                Task.status == TaskStatus.IN_PROGRESS,
                Task.superseded_at.is_(None),
            )
            .order_by(Task.updated_at.desc())
            .limit(1)
        )
        planning = (
            await session.scalars(
                select(Task)
                .where(
                    Task.stage.in_((TaskStage.BRIEFING, TaskStage.PLANNING)),
                    Task.superseded_at.is_(None),
                )
                .order_by(Task.updated_at.desc())
                .limit(3)
            )
        ).all()
        action = await session.scalar(
            select(ActionRun)
            .where(ActionRun.status == "running")
            .order_by(ActionRun.started_at.desc(), ActionRun.id)
            .limit(1)
        )
        ready = int(
            await session.scalar(
                select(func.count())
                .select_from(Task)
                .where(Task.status == TaskStatus.READY, Task.superseded_at.is_(None))
            )
            or 0
        )
        action_queue = int(
            await session.scalar(
                select(func.count())
                .select_from(ActionRun)
                .where(ActionRun.status == "queued")
            )
            or 0
        )

    lines = ["CARLO status", ""]
    lines.append(
        f"Implementation: {implementation.id} — {implementation.stage.value}"
        if implementation
        else "Implementation: idle"
    )
    if action:
        step = f", step {action.current_step}" if action.current_step is not None else ""
        lines.append(
            f"Action: {action.action_name} #{action.id} — {action.internal_stage}{step}"
        )
    else:
        lines.append("Action: idle")
    lines.append(
        "Planning: " + ", ".join(f"{task.id} — {task.stage.value}" for task in planning)
        if planning
        else "Planning: idle"
    )
    lines.extend((f"Ready queue: {ready}", f"Action queue: {action_queue}"))
    return "\n".join(lines)


async def notification_loop(
    notifier: TelegramNotifier, active_task: Callable[[], str | None],
) -> None:
    await notifier.initialize_cursor()
    loop = asyncio.get_running_loop()
    next_heartbeat_check = loop.time()
    while True:
        task_id = active_task()
        if task_id is not None and loop.time() >= next_heartbeat_check:
            next_heartbeat_check = loop.time() + 30
            try:
                await notifier.queue_heartbeat(task_id)
            except Exception:
                logger.exception("Telegram progress update failed")
        try:
            delivered = await notifier.deliver_next()
        except Exception:
            logger.exception("Telegram notification cycle failed")
            delivered = False
        await asyncio.sleep(0.25 if delivered else 2)


async def command_loop(bot: TelegramCommandBot) -> None:
    retry_seconds = 2
    unavailable = False
    while True:
        try:
            await bot.poll_once()
            if unavailable:
                logger.info("Telegram command polling recovered")
            retry_seconds = 2
            unavailable = False
        except TelegramError as error:
            logger.warning(
                "Telegram command polling unavailable; retrying in %ss: %s",
                retry_seconds,
                error,
            )
            unavailable = True
            await asyncio.sleep(retry_seconds)
            retry_seconds = min(retry_seconds * 2, 60)
        except Exception:
            logger.exception("Telegram command cycle failed")
            await asyncio.sleep(2)
