import asyncio
import json
import os
import re
import shlex
import signal
from datetime import UTC, datetime
from dataclasses import asdict, dataclass, replace
from collections.abc import Awaitable, Callable
from pathlib import Path
from time import monotonic, time_ns
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from .domain import (
    AttemptSignal,
    TaskStage,
    TaskStatus,
    ValidationSnapshot,
    assess_progress,
    detect_stall,
    fingerprint,
    transition,
)
from .config import DEFAULT_ARTIFACT_ROOT
from .pipelines import enqueue_approved
from .git import Checkout, GitError, GitWorkspace, parent_branch_name
from .macos import InterventionRequired, check_ui_result
from .models import (
    AgentProfile as AgentProfileRecord,
    Attempt,
    Escalation,
    Event,
    PlanRevision,
    Project,
    Task,
    ValidationRun,
)
from .model_providers import (
    CompactionTokens,
    CredentialCipher,
    IMPLEMENTATION_TOOLS,
    context_pack_budget,
    implementation_planning_target,
    model_runtime_evidence,
    resolve_agent_profile,
)
from .provider import AgentProfile, AgentResult, CodingAgentProvider, ContextLimitError, OutputLimitError
from .context_pack import ContextPackBudgetExceeded, ContextPackError, build_context_pack
from .execution_telemetry import ExecutionTelemetry, ToolBudgetExceeded
from .model_usage import record_model_usage
from .agent_activity import TASK_AGENT_EVENTS, record_agent_selection, record_agent_event
from .provider import PiProvider, ExecutionBudgetExceeded
from .planning import FeatureTask, ImplementationTask, Planner, PlanningError, PlanningQuestion, PlanningRequest
from .work_package_escalation import work_package_changes
from .validation_review import AMENDMENT, amend_validation_commands, final_parent_plan
from .task_start import ensure_parent_start
from .xcode_validation import prepare_capture, read_results, result_summary
from .test_reports import PROJECT_REPORT_PATH, export_xcode_attachments, report_environment, snapshot_project_report
from .downloads import DeliveryError, archive_delivery
from .planning import DeliveryContract
from .api import _planning_activity, work_package_example

IMPLEMENTATION_LOCK = 1_128_352_847
MAX_INTERRUPTS = 3
VALIDATION_TIMEOUT_SECONDS = 30 * 60


def _validation_command_key(command: str) -> str:
    # Shell quoting and expansion can change meaning even when shlex yields the same argv.
    if any(character in command for character in "$`*?[]~&|;()<>\n\\#"):
        return json.dumps({"shell": command.strip()})
    try:
        return json.dumps(shlex.split(command))
    except ValueError:
        return command


class ValidationCleanupError(RuntimeError):
    """The validation leader is still running after bounded cleanup."""


async def _terminate_validation(process: asyncio.subprocess.Process) -> list[str]:
    warnings = []
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError as error:
            warnings.append(f"{sig.name} denied for validation process group {process.pid}: {error}")
            if process.returncode is None:
                try:
                    process.send_signal(sig)
                except ProcessLookupError:
                    pass
                except PermissionError as error:
                    warnings.append(f"{sig.name} denied for validation process {process.pid}: {error}")
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            pass
    return warnings


def _json_object(output: str, *required_keys: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, character in enumerate(output):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(output[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and all(key in value for key in required_keys):
            return value
    raise ValueError("planner returned no valid JSON object")


class TaskStopRequested(BaseException):
    """Raised inside the Pi stream handler when the task was stopped mid-run."""
TaskRunner = Callable[[str], Awaitable[str]]


def _scope_warning_events(task: Task, payload: dict[str, Any]) -> list[Event]:
    events = [Event(task_id=task.id, type="execution.scope_warning", payload=payload)]
    if task.parent_task_id:
        events.append(Event(task_id=task.parent_task_id, type="subtask.scope_warning", payload={
            **payload, "child_id": task.id,
        }))
    return events


@dataclass(frozen=True, slots=True)
class ValidationBatch:
    passed: bool
    snapshot: ValidationSnapshot
    fingerprint: str
    summary: str
    parent_failed: bool = False


def _validation_feedback(runs: list[dict]) -> str:
    failed = [run for run in runs if run["exit_code"] not in (None, 0)]
    selected = failed or runs
    allowance = max(300, 6000 // max(1, len(selected)))
    return "\n\n".join(
        f"Command: {run['command']}\nExit code: {run['exit_code']} · {run['classification']}\n"
        f"Log: {run.get('artifact_path') or 'Not recorded'}\n{run['summary'][-allowance:]}"
        for run in selected
    )


class Orchestrator:
    def __init__(
        self,
        engine: AsyncEngine,
        session_factory: async_sessionmaker[AsyncSession],
        runner: TaskRunner,
        artifact_root: Path = Path(DEFAULT_ARTIFACT_ROOT),
    ) -> None:
        self.artifact_root = artifact_root
        self.engine = engine
        self.session_factory = session_factory
        self.runner = runner
        self.active_task_id: str | None = None

    async def run_next(self) -> str | None:
        async with self.engine.connect() as lock_connection:
            await lock_connection.execute(
                text("SELECT pg_advisory_lock(:key)"), {"key": IMPLEMENTATION_LOCK}
            )
            await lock_connection.commit()
            try:
                task_id = await self._claim_next()
                if task_id is None:
                    return None
                self.active_task_id = task_id
                try:
                    outcome = await self.runner(task_id)
                except InterventionRequired as error:
                    await self._finish(task_id, "blocked", reason=str(error), intervention=True)
                    return task_id
                except ExecutionBudgetExceeded:
                    await self._finish(task_id, "blocked")
                    return task_id
                except ContextLimitError as error:
                    await self._context_limit(task_id, error)
                    await self._finish(task_id, "failed")
                    return task_id
                except GitError as error:
                    await self._interrupt(task_id, error)
                    await self._finish(task_id, "failed")
                    return task_id
                except TaskStopRequested:
                    return task_id
                except (ValidationCleanupError, DeliveryError) as error:
                    await self._finish(task_id, "blocked", reason=str(error))
                    return task_id
                except Exception as error:
                    interruptions = await self._interrupt(task_id, error)
                    if interruptions >= MAX_INTERRUPTS:
                        await self._finish(task_id, "failed")
                        return task_id
                    raise
                if outcome == "awaiting_parent_validation_approval" or not await self._still_running(task_id):
                    return task_id
                await self._finish(task_id, outcome)
                return task_id
            finally:
                self.active_task_id = None
                await lock_connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": IMPLEMENTATION_LOCK},
                )
                await lock_connection.commit()

    async def _context_limit(self, task_id: str, error: ContextLimitError) -> None:
        async with self.session_factory() as session:
            task = await session.get(Task, task_id)
            if task is None:
                return
            session.add(
                Event(
                    task=task,
                    type="execution.context_limit",
                    payload={"error": str(error)[:500]},
                )
            )
            await session.commit()

    async def _claim_next(self) -> str | None:
        async with self.session_factory() as session:
            active_tasks = (
                await session.scalars(
                    select(Task)
                    .where(
                        Task.status == TaskStatus.IN_PROGRESS,
                        Task.stage != TaskStage.BLOCKED,
                        Task.superseded_at.is_(None),
                    )
                    .order_by(Task.created_at, Task.id)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            active = None
            for candidate in active_tasks:
                if await self._eligible(session, candidate):
                    active = candidate
                    break
            if active is not None:
                session.add(Event(task=active, type="recovery.resumed", payload={}))
                await session.commit()
                return active.id
            ready_tasks = (
                await session.scalars(
                    select(Task)
                    .where(
                        Task.status == TaskStatus.READY,
                        Task.stage == TaskStage.QUEUED,
                        Task.superseded_at.is_(None),
                    )
                    .order_by(Task.priority.desc(), Task.created_at, Task.id)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            task = None
            for candidate in ready_tasks:
                if await self._eligible(session, candidate):
                    task = candidate
                    break
            if task is None:
                return None
            task.status, task.stage = transition(task.status, task.stage, "start")
            task.version += 1
            session.add(Event(task=task, type="execution.started", payload={}))
            await session.commit()
            return task.id

    async def _still_running(self, task_id: str) -> bool:
        async with self.session_factory() as session:
            task = await session.get(Task, task_id)
            return (
                task is not None
                and task.status == TaskStatus.IN_PROGRESS
                and task.superseded_at is None
            )

    @staticmethod
    async def _eligible(session: AsyncSession, task: Task) -> bool:
        if task.superseded_at is not None:
            return False
        if await session.scalar(
            select(func.count(Task.id)).where(
                Task.parent_task_id == task.id,
                Task.superseded_at.is_(None),
            )
        ):
            return False
        if task.parent_task_id is None:
            return await Orchestrator._root_unblocked(session, task)
        parent = await session.get(Task, task.parent_task_id)
        if parent is None or (parent.status, parent.stage) != (
            TaskStatus.IN_PROGRESS,
            TaskStage.IMPLEMENTING,
        ):
            return False
        if not await Orchestrator._root_unblocked(session, parent):
            return False
        unfinished = await session.scalar(
            select(func.count(Task.id)).where(
                Task.parent_task_id == task.parent_task_id,
                Task.superseded_at.is_(None),
                Task.subtask_position < task.subtask_position,
                Task.status != TaskStatus.DONE,
            )
        )
        return not unfinished

    @staticmethod
    async def _root_unblocked(session: AsyncSession, root: Task) -> bool:
        for dep_id in root.depends_on_task_ids:
            dependency = await session.get(Task, dep_id)
            if dependency is None or dependency.status != TaskStatus.DONE:
                return False
        blocked_ahead = await session.scalar(
            select(func.count(Task.id)).where(
                Task.project_id == root.project_id,
                Task.parent_task_id.is_(None),
                Task.id != root.id,
                Task.superseded_at.is_(None),
                Task.sequence < root.sequence,
                Task.status != TaskStatus.DONE,
            )
        )
        return not blocked_ahead

    async def _finish(self, task_id: str, outcome: str, *, reason: str | None = None,
                      intervention: bool = False) -> None:
        async with self.session_factory() as session:
            task = await session.scalar(select(Task).where(Task.id == task_id).with_for_update())
            if task is None:
                raise RuntimeError(f"active task {task_id} disappeared")
            if task.status != TaskStatus.IN_PROGRESS:
                return
            previous_stage = task.stage
            target = None
            if outcome == "validated":
                if task.branch_name is not None or task.worktree_path is not None:
                    checkpoint = task.checkpoint_sha
                    if checkpoint is None:
                        raise GitError("validated task has no checkpoint")
                    target = await self._promotion_target(session, task)
                    if target is not None:
                        workspace = GitWorkspace(
                            Path(task.project.repository_path),
                            task.project.integration_branch,
                        )
                        try:
                            await workspace.promote(checkpoint)
                        except GitError as error:
                            task.status = TaskStatus.IN_PROGRESS
                            task.stage = TaskStage.BLOCKED
                            task.version += 1
                            session.add(
                                Event(
                                    task=task,
                                    type="git.integration_promotion_failed",
                                    payload={
                                        "integration_branch": task.project.integration_branch,
                                        "error": str(error),
                                    },
                                )
                            )
                            await self._sync_parent(session, task)
                            await session.commit()
                            return
                        target.checkpoint_sha = checkpoint
                        session.add(
                            Event(
                                task=target,
                                type="git.integration_promoted",
                                payload={
                                    "integration_branch": task.project.integration_branch,
                                    "checkpoint": checkpoint,
                                },
                            )
                        )
                task.stage = TaskStage.VALIDATING
                task.status, task.stage = transition(
                    task.status, task.stage, "validated"
                )
                event_type = "execution.completed"
            elif outcome == "blocked":
                task.status = TaskStatus.IN_PROGRESS
                task.stage = TaskStage.BLOCKED
                event_type = "execution.blocked"
            else:
                task.status = TaskStatus.FAILED
                task.stage = TaskStage.BLOCKED
                event_type = "execution.failed"
            task.version += 1
            payload = {"outcome": outcome, **({"reason": reason} if reason else {})}
            if intervention:
                payload.update(intervention=True, resume_validation=previous_stage == TaskStage.VALIDATING,
                               version=task.version)
            session.add(Event(task=task, type=event_type, payload=payload))
            await self._sync_parent(session, task)
            if target is not None and target.status == TaskStatus.DONE:
                await enqueue_approved(session, target, self.artifact_root)
            await session.commit()

    @staticmethod
    async def _promotion_target(
        session: AsyncSession, task: Task
    ) -> Task | None:
        if task.parent_task_id is None:
            return task
        parent = await session.scalar(
            select(Task).where(Task.id == task.parent_task_id).with_for_update()
        )
        if parent is None:
            raise GitError("parent task is missing")
        unfinished = await session.scalar(
            select(func.count(Task.id)).where(
                Task.parent_task_id == parent.id,
                Task.superseded_at.is_(None),
                Task.id != task.id,
                Task.status != TaskStatus.DONE,
            )
        )
        return parent if not unfinished else None

    @staticmethod
    async def _sync_parent(session: AsyncSession, child: Task) -> None:
        if child.parent_task_id is None or child.superseded_at is not None:
            return
        parent = await session.scalar(
            select(Task).where(Task.id == child.parent_task_id).with_for_update()
        )
        if parent is None:
            return
        siblings = list(
            (
                await session.scalars(
                    select(Task)
                    .where(
                        Task.parent_task_id == parent.id,
                        Task.superseded_at.is_(None),
                    )
                    .order_by(Task.subtask_position)
                )
            ).all()
        )
        previous = (parent.status, parent.stage)
        event_type = None
        if siblings and all(sibling.status == TaskStatus.DONE for sibling in siblings):
            parent.status, parent.stage = TaskStatus.DONE, TaskStage.COMPLETE
            parent.checkpoint_sha = siblings[-1].checkpoint_sha
            event_type = "subtasks.completed"
        elif any(sibling.status == TaskStatus.FAILED for sibling in siblings):
            parent.status, parent.stage = TaskStatus.FAILED, TaskStage.BLOCKED
            event_type = "subtasks.blocked"
        elif any(sibling.stage == TaskStage.BLOCKED for sibling in siblings):
            parent.status, parent.stage = TaskStatus.IN_PROGRESS, TaskStage.BLOCKED
            event_type = "subtasks.blocked"
        else:
            parent.status, parent.stage = TaskStatus.IN_PROGRESS, TaskStage.IMPLEMENTING
        if previous != (parent.status, parent.stage):
            parent.version += 1
            if event_type:
                session.add(Event(task=parent, type=event_type, payload={"child": child.id}))

    async def _interrupt(self, task_id: str, error: Exception) -> int:
        async with self.session_factory() as session:
            task = await session.get(Task, task_id)
            if task is None:
                return 0
            cycle_start = int(
                await session.scalar(
                    select(func.coalesce(func.max(Event.sequence), 0)).where(
                        Event.task_id == task_id,
                        Event.type == "task.rework.started",
                    )
                )
                or 0
            )
            interruptions = (
                await session.scalar(
                    select(func.count(Event.sequence)).where(
                        Event.task_id == task_id,
                        Event.type == "execution.interrupted",
                        Event.sequence > cycle_start,
                    )
                )
                or 0
            ) + 1
            task.version += 1
            session.add(
                Event(
                    task=task,
                    type="execution.interrupted",
                    payload={
                        "error_type": type(error).__name__,
                        "error": str(error)[:500],
                        "interruption": interruptions,
                        "limit": MAX_INTERRUPTS,
                    },
                )
            )
            await session.commit()
            return interruptions


class ImplementationPipeline:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        provider: CodingAgentProvider,
        artifact_root: Path,
        max_attempts: int = 20,
        credential_cipher: CredentialCipher | None = None,
        request_diagnostics: bool = False,
        max_escalations: int = 3,
        *,
        context_pack_budget_tokens: int | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.provider = provider
        self.artifact_root = artifact_root
        self.max_attempts = max_attempts
        self.credential_cipher = credential_cipher
        self.context_pack_budget_tokens = context_pack_budget_tokens
        self.request_diagnostics = request_diagnostics
        self.max_escalations = max_escalations

    async def run(self, task_id: str, prior_history: list[AttemptSignal] | None = None) -> str:
        task, plan, implementation, escalation, coder_expert = await self._context(task_id)
        repository = Path(task.project.repository_path).resolve()
        workspace = GitWorkspace(repository, task.project.integration_branch)
        branch_owner_id, branch_owner_title = task.id, task.title
        if task.parent_task_id is not None:
            async with self.session_factory() as session:
                parent = await session.get(Task, task.parent_task_id)
                if parent is None:
                    raise GitError("parent task is missing")
                branch_owner_id, branch_owner_title = parent.id, parent.title
        _, previous_cycle_attempt, focused_retry = (
            await self._rework_context(task_id)
        )
        retry_feedback = (
            await self._latest_validation_feedback(task_id) if focused_retry else None
        )
        base_ref = None
        if task.parent_task_id is not None and task.subtask_position:
            async with self.session_factory() as session:
                predecessor = await session.scalar(
                    select(Task).where(
                        Task.parent_task_id == task.parent_task_id,
                        Task.superseded_at.is_(None),
                        Task.subtask_position == task.subtask_position - 1,
                    )
                )
                if predecessor is None or predecessor.checkpoint_sha is None:
                    raise GitError("previous subtask has no validated checkpoint")
                base_ref = predecessor.checkpoint_sha
        expected_branch = parent_branch_name(branch_owner_id, branch_owner_title)
        if task.worktree_path and Path(task.worktree_path).resolve() != repository:
            raise GitError("saved checkout is outside the registered project")
        if task.branch_name and task.branch_name != expected_branch:
            raise GitError("saved checkout does not use the parent task branch")
        async with self.session_factory() as session:
            owner = await session.get(Task, task.parent_task_id or task.id)
            if owner is None:
                raise GitError("parent task is missing")
            parent_start = await ensure_parent_start(session, owner)
            await session.commit()
        worktree = await workspace.prepare(
            branch_owner_id, branch_owner_title, base_ref=base_ref
        )
        if task.worktree_path != str(worktree.path) or task.branch_name != worktree.branch:
            async with self.session_factory() as session:
                current = await self._require_running(session, task_id, lock=True)
                current.branch_name = worktree.branch
                current.worktree_path = str(worktree.path)
                current.stage = TaskStage.IMPLEMENTING
                session.add(
                    Event(
                        task=current,
                        type="git.checkout_prepared",
                        payload={"branch": worktree.branch, "path": str(worktree.path)},
                    )
                )
                await session.commit()

        if task.parent_task_id is not None:
            packages = plan.metadata_json.get("implementation_tasks") or []
            if len(packages) == 1 and "files" not in packages[0]:
                await self._restore_for_technical_replan(task, workspace, worktree, base_ref or parent_start)
                technical = await self._prepare_technical_plan(task, plan, worktree)
                if technical == "blocked":
                    return "blocked"
                if technical is None:
                    return "failed"
                plan = technical

        comparison_base = None
        if task.parent_task_id is not None:
            async with self.session_factory() as session:
                verified_checkpoint = await session.scalar(select(Attempt.checkpoint_sha).where(
                    Attempt.task_id == task.id, Attempt.outcome == "verified",
                    Attempt.checkpoint_sha.is_not(None),
                ).order_by(Attempt.number.desc()).limit(1))
            # Partial checkpoints and agent commits must stay visible across retries.
            comparison_base = verified_checkpoint or base_ref or parent_start
            await workspace._require_checkpoint(comparison_base)

        previous: ValidationSnapshot | None = None
        history: list[AttemptSignal] = list(prior_history or [])
        decision = await self._coding_decision(task_id)
        strategy = str(decision.payload.get("strategy", "approved_plan")) if decision else "approved_plan"
        if decision and decision.type in {"advisor.worker_selected", "escalation.agent_selected"}:
            focused_retry = True
            validation_feedback = await self._latest_validation_feedback(task_id)
            retry_feedback = f"Advisor diagnosis: {decision.payload.get('reason', '')}\nAdvisor strategy: {strategy}\n{validation_feedback or ''}"
        parent_failure = False
        if task.stage == TaskStage.VALIDATING:
            async with self.session_factory() as session:
                interrupted = await session.scalar(
                    select(Attempt)
                    .where(Attempt.task_id == task_id)
                    .order_by(Attempt.number.desc())
                    .limit(1)
                )
            if interrupted is None:
                return "failed"
            recovered = await self._validate(
                task,
                plan,
                worktree,
                interrupted.id,
                interrupted.number,
            )
            if recovered.passed:
                checkpoint = await workspace.checkpoint(
                    worktree, f"attempt {interrupted.number} recovered and validated"
                )
                await self._finish_attempt(
                    task_id,
                    interrupted.id,
                    "verified",
                    checkpoint,
                    None,
                    recovered,
                )
                next_plan = (
                    await self._advance_technical_slice(task_id, plan, interrupted.number)
                    if task.parent_task_id is not None else None
                )
                if next_plan is not None:
                    return await self.run(task_id, [])
                await self._publish_delivery(task, plan, worktree, checkpoint)
                return "validated"
            if interrupted.outcome is None and interrupted.progress.get(AMENDMENT):
                await self._finish_attempt(task_id, interrupted.id, "validation_failed", None, None, recovered)
            previous = recovered.snapshot
            retry_feedback = recovered.summary
            focused_retry = True
            parent_failure = recovered.parent_failed
        coding_profile_id = await self._coding_profile_id(task_id, implementation, coder_expert)
        selected_profile = await self._resolve_profile(coding_profile_id, project=task.project)
        policy = selected_profile.execution_policy
        start = await self._next_attempt_number(task_id)
        attempts_used = max(0, start - 1 - previous_cycle_attempt)
        attempts_left = max(0, self.max_attempts - attempts_used)
        had_attempt_capacity = attempts_left > 0
        resume_advisor = None
        async with self.session_factory() as session:
            if focused_retry and task.parent_task_id and start == previous_cycle_attempt + 1:
                review = await session.scalar(select(Escalation).where(
                    Escalation.task_id == task_id, Escalation.reason == "work_package",
                ).order_by(Escalation.id.desc()).limit(1))
                retry = await session.scalar(select(Event).where(
                    Event.task_id == task_id, Event.type == "task.retry.started",
                ).order_by(Event.sequence.desc()).limit(1))
                if review and retry and review.status == "failed" and plan.created_at <= review.created_at <= retry.created_at:
                    resume_advisor = {"review_id": review.id, "error": review.diagnosis or "Invalid Advisor response"}
            latest_revision = await session.scalar(
                select(Event)
                .where(
                    Event.task_id == task_id,
                    Event.type.in_(("escalation.package_revised", "escalation.agent_selected", "advisor.worker_selected", "planning.technical.slice_advanced")),
                )
                .order_by(Event.sequence.desc())
                .limit(1)
            )
            local_cycle_attempt = max(
                previous_cycle_attempt,
                int(latest_revision.payload.get("previous_attempt", 0))
                if latest_revision else 0,
            )
            cycle_outcomes = list(await session.scalars(
                select(Attempt.outcome)
                .where(
                    Attempt.task_id == task_id,
                    Attempt.number > local_cycle_attempt,
                )
                .order_by(Attempt.number)
            ))
        productive_attempts_used = sum(
            outcome != "budget_exceeded" for outcome in cycle_outcomes
        )
        if "max_attempts" in policy:
            async with self.session_factory() as session:
                profile_outcomes = list(await session.scalars(select(Attempt.outcome).where(
                    Attempt.task_id == task_id, Attempt.profile_id == coding_profile_id,
                    Attempt.number > local_cycle_attempt,
                )))
            attempts_left = max(0, policy["max_attempts"] - len(profile_outcomes))
            productive_attempts_used = sum(outcome != "budget_exceeded" for outcome in profile_outcomes)
            had_attempt_capacity = attempts_left > 0
        productive_limit = policy.get("max_attempts", 3)
        productive_attempts_left = (
            min(attempts_left, max(0, productive_limit - productive_attempts_used))
            if task.parent_task_id is not None else attempts_left
        )
        consecutive_budget_overruns = 0
        output_recovery_used = "output_limit_reached" in cycle_outcomes
        output_limit_reason: str | None = None
        for outcome in reversed(cycle_outcomes):
            if outcome != "budget_exceeded":
                break
            consecutive_budget_overruns += 1
        if resume_advisor:
            attempts_left = productive_attempts_left = 0
            had_attempt_capacity = True
            async with self.session_factory() as session:
                await self._require_running(session, task_id)
                session.add(Event(task_id=task_id, type="advisor.review_resumed", payload=resume_advisor))
                await session.commit()
        if focused_retry and decision and decision.type == "task.retry.started" and task.stage != TaskStage.VALIDATING:
            async with self.session_factory() as session:
                parent_plan = await final_parent_plan(session, task, plan)
            if parent_plan:
                parent_commands = parent_plan.metadata_json.get("validation_commands") or task.project.validation_commands
                parent_failure = any(
                    run.command in parent_commands for run in await self._latest_failed_validations(task_id)
                )
        if parent_failure:
            attempts_left = productive_attempts_left = 0
            had_attempt_capacity = True
        packages = plan.metadata_json.get("implementation_tasks", [])
        recovery_checkpoint: str | None = None
        number = start
        while (
            attempts_left > 0
            and productive_attempts_left > 0
            and consecutive_budget_overruns < 3
        ):
            coding_profile_id = await self._coding_profile_id(task_id, implementation, coder_expert)
            implementation_profile = await self._resolve_profile(
                coding_profile_id,
                project=task.project,
                extra_skills=tuple(
                    resource for resource in (
                        *plan.metadata_json.get("packages", []),
                        *plan.metadata_json.get("skills", []),
                    ) if isinstance(resource, str)
                ),
            )
            changed_profile = coding_profile_id != selected_profile.profile_id
            selected_profile = implementation_profile
            policy = implementation_profile.execution_policy
            if "max_attempts" in policy:
                async with self.session_factory() as session:
                    assigned_attempts = int(await session.scalar(select(func.count(Attempt.id)).where(
                        Attempt.task_id == task_id, Attempt.profile_id == coding_profile_id,
                        Attempt.number > local_cycle_attempt,
                    )) or 0)
                attempts_left = max(0, policy["max_attempts"] - assigned_attempts)
            elif changed_profile:
                attempts_left = max(0, self.max_attempts - (number - 1 - previous_cycle_attempt))
            if attempts_left <= 0:
                break
            await self._record_model_runtime(task_id, model_runtime_evidence(implementation_profile))
            model = implementation_profile.resolved_model
            pack_budget = self.context_pack_budget_tokens or (
                context_pack_budget(
                    model.context_window, model.max_tokens, model.context_window_percent,
                    CompactionTokens(model.reserve_tokens, model.keep_recent_tokens),
                ) if model else None
            )
            attempts_left -= 1
            current_number = number
            number += 1
            is_recovery_attempt = recovery_checkpoint is not None
            runtime_instruction = (
                self._context_recovery_instruction(task, recovery_checkpoint)
                if recovery_checkpoint
                else self._focused_retry_instruction(task, retry_feedback)
                if focused_retry
                else self._implementation_instruction(task, plan, strategy)
            )
            if output_limit_reason and focused_retry:
                runtime_instruction += (
                    "\nThe previous Worker session ended at a per-response output limit. "
                    "Preserve its checkout changes. Start with the narrowest incomplete check, "
                    "inspect its first failure, and make one focused correction at a time."
                )
            if task.parent_task_id is not None:
                try:
                    if pack_budget is None:
                        raise ContextPackError("implementation model has no context limits")
                    if not isinstance(packages, list) or len(packages) != 1:
                        raise ContextPackError("subtask has no single complete work package; replan required")
                    context_brief = plan.brief_markdown
                    if plan.metadata_json.get("delivery"):
                        context_brief += "\n\nApproved delivery:\n" + json.dumps(plan.metadata_json["delivery"], ensure_ascii=False)
                    if plan.metadata_json.get("feature_task"):
                        context_brief += (
                            f"\n\nTechnical evidence:\n{plan.metadata_json.get('technical_brief', '')}"
                            f"\n\nTechnical plan:\n{plan.plan_markdown}"
                        )
                        predecessors = plan.metadata_json.get("verified_predecessors") or []
                        if predecessors:
                            context_brief += f"\n\nVerified predecessors:\n{json.dumps(predecessors, ensure_ascii=False)}"
                    pack = build_context_pack(
                        worktree.path, packages[0],
                        max_tokens=pack_budget,
                        brief=context_brief,
                    )
                    if not is_recovery_attempt and not focused_retry:
                        runtime_instruction = f"Current strategy: {strategy}"
                except ContextPackError as error:
                    await self._record_context_pack_replan(task_id, error)
                    return "failed"
                instruction = (
                    f"{pack}\n"
                    f"Runtime state:\n{runtime_instruction}\n"
                    "Work only inside the project checkout. Run no undeclared deployment commands."
                )
            else:
                instruction = runtime_instruction
            provider_session_id = f"{task_id}-{implementation_profile.name}-{current_number}"
            attempt_id = await self._start_attempt(
                task_id, coding_profile_id, current_number, instruction, provider_session_id,
                slice_title=packages[0].get("title") if task.parent_task_id else None,
                base_checkpoint=task.checkpoint_sha,
            )
            meter = None
            if task.parent_task_id is not None:
                package = packages[0]
                hard_limit = implementation_profile.execution_policy.get("max_tool_calls", 200)
                soft_limit = min(100, hard_limit - 1)
                meter = ExecutionTelemetry(
                    worktree.path,
                    {file["path"] for file in package["files"]},
                    min(package.get("budget", {}).get("max_tool_calls", 30), max(1, soft_limit)),
                    soft_tool_calls=soft_limit, hard_tool_calls=hard_limit,
                )
            step_handler = self._pi_step_handler(task_id)

            async def on_event(event: dict[str, Any]) -> None:
                if meter is not None:
                    old_reads = len(meter.outside_reads)
                    was_soft = meter.soft_budget_exceeded
                    meter.observe(event)
                    if not was_soft and meter.soft_budget_exceeded:
                        await self._record_soft_tool_budget(
                            task_id, current_number, meter.tool_calls, meter.estimated_tool_calls, meter.soft_tool_calls
                        )
                    for path in meter.outside_reads[old_reads:]:
                        await self._record_outside_read(task_id, current_number, path)
                await step_handler(event)

            try:
                args = (implementation_profile, instruction, str(worktree.path), provider_session_id)
                if isinstance(self.provider, PiProvider):
                    result = await self.provider.run(
                        *args, on_event=on_event,
                        max_tool_calls=meter.hard_tool_calls if meter else None,
                        request_diagnostics=self.request_diagnostics,
                        retry=current_number > local_cycle_attempt + 1,
                        continue_truncated=False,
                    )
                else:
                    result = await self.provider.run(*args, on_event=on_event)
            except InterventionRequired as error:
                await self._mark_attempt_outcome(task_id, attempt_id, "interrupted", str(error), emit_event=False)
                raise
            except ExecutionBudgetExceeded as error:
                await self._mark_attempt_outcome(task_id, attempt_id, "policy_budget_exceeded", str(error))
                if meter is not None:
                    await self._record_session_metrics(task_id, current_number, meter.summary("policy_budget_exceeded"))
                return "blocked"
            except ToolBudgetExceeded as error:
                await self._mark_attempt_outcome(task_id, attempt_id, "budget_exceeded", str(error))
                if meter is not None:
                    await self._record_session_metrics(task_id, current_number, meter.summary("budget_exceeded"))
                history.append(AttemptSignal("tool_budget_exceeded", await workspace.diff_hash(worktree, base_ref=comparison_base), strategy))
                focused_retry = True
                consecutive_budget_overruns += 1
                if consecutive_budget_overruns >= 3:
                    break
                continue
            except OutputLimitError as error:
                productive_attempts_left -= 1
                exhausted = attempts_left <= 0 or productive_attempts_left <= 0
                review = output_recovery_used or exhausted or (meter is not None and meter.soft_budget_exceeded)
                diff_hash = await workspace.diff_hash(worktree, base_ref=comparison_base)
                history.append(AttemptSignal("output_limit_reached", diff_hash, strategy))
                output_limit_reason = (
                    f"Worker attempt {current_number} reached its per-response output limit. "
                    "Inspect the current checkout and the latest test evidence. Identify the first failing "
                    "assertion, then reduce the work to one independently verifiable outcome."
                )
                await self._mark_attempt_outcome(
                    task_id, attempt_id, "output_limit_reached", str(error),
                    details={"attempt": current_number, "next_step": (
                        "advisor_review" if review and task.parent_task_id else "stopped" if review else "fresh_session"
                    ), "base_checkpoint": task.checkpoint_sha},
                )
                if meter is not None:
                    await self._record_session_metrics(task_id, current_number, meter.summary("output_limit_reached"))
                if review:
                    break
                output_recovery_used = True
                focused_retry = True
                retry_feedback = await self._latest_validation_feedback(task_id)
                continue
            except ContextLimitError as error:
                productive_attempts_left -= 1
                was_recovery = recovery_checkpoint is not None
                recovery_checkpoint = await workspace.checkpoint(
                    worktree, f"attempt {current_number} reached context limit"
                )
                await self._record_context_limit(
                    task_id, attempt_id, current_number, recovery_checkpoint, error
                )
                if meter is not None:
                    await self._record_session_metrics(task_id, current_number, meter.summary("failed"))
                if was_recovery:
                    return "failed"
                continue
            except Exception as error:
                await self._mark_attempt_outcome(
                    task_id,
                    attempt_id,
                    "failed",
                    str(error) or error.__class__.__name__,
                    emit_event=False,
                )
                if meter is not None:
                    await self._record_session_metrics(task_id, current_number, meter.summary("failed"))
                raise
            output_limit_reason = None
            productive_attempts_left -= 1
            consecutive_budget_overruns = 0
            recovery_checkpoint = None
            focused_retry = False
            retry_feedback = None
            await self._record_provider_result(task_id, attempt_id, current_number, result)
            if task.parent_task_id is not None:
                task_packages = plan.metadata_json.get("technical_packages") or packages
                editable = {
                    item["path"]
                    for package in task_packages
                    for item in package["files"]
                    if item["mode"] in {"edit", "create"}
                }
                unexpected = sorted(
                    await workspace.changed_paths(worktree, base_ref=comparison_base) - editable
                )
                if unexpected:
                    await self._record_scope_warning(task_id, {
                        "kind": "file_scope", "attempt": current_number,
                        "paths": unexpected, "baseline": comparison_base,
                        "summary": "Changed files outside the suggested task scope",
                    })
            deviation = major_deviation(result.output)
            if deviation:
                await self._record_scope_warning(task_id, {
                    "kind": "declared_divergence", "attempt": current_number, **deviation,
                })
            await self._set_stage(task_id, TaskStage.VALIDATING)
            batch = await self._validate(task, plan, worktree, attempt_id, current_number)
            if batch.passed:
                checkpoint = await workspace.checkpoint(
                    worktree, f"attempt {current_number} validated"
                )
                await self._finish_attempt(
                    task_id, attempt_id, "verified", checkpoint, None, batch
                )
                next_plan = (
                    await self._advance_technical_slice(task_id, plan, current_number)
                    if task.parent_task_id is not None else None
                )
                if next_plan is not None:
                    if meter is not None:
                        await self._record_session_metrics(task_id, current_number, meter.summary("slice_done"))
                    return await self.run(task_id, [])
                if meter is not None:
                    await self._record_session_metrics(task_id, current_number, meter.summary("done"))
                await self._publish_delivery(task, plan, worktree, checkpoint)
                return "validated"

            diff_hash = await workspace.diff_hash(worktree, base_ref=comparison_base)
            signal = AttemptSignal(batch.fingerprint, diff_hash, strategy)
            history.append(signal)
            await self._finish_attempt(
                task_id, attempt_id, "validation_failed", None, diff_hash, batch
            )
            if meter is not None:
                await self._record_session_metrics(task_id, current_number, meter.summary("failed"))
            if previous and assess_progress(previous, batch.snapshot).is_progress:
                checkpoint = await workspace.checkpoint(
                    worktree, f"attempt {current_number} improved validation"
                )
                await self._set_checkpoint(task_id, checkpoint)
            previous = batch.snapshot
            retry_feedback = batch.summary
            focused_retry = True
            stalled = detect_stall(history)
            if stalled and task.parent_task_id is None:
                root_count = await self._escalation_count(task_id)
                if root_count < policy.get("max_escalations", self.max_escalations):
                    strategy = await self._escalate(
                        task,
                        plan,
                        await self._resolve_profile(escalation.id, project=task.project),
                        worktree,
                        stalled.reason,
                        history,
                        batch,
                        coder_expert=coder_expert,
                    )
                    if strategy is None:
                        return "blocked"
                    return await self.run(task_id, history)
            await self._set_stage(task_id, TaskStage.IMPLEMENTING)
            if task.parent_task_id and (batch.parent_failed or stalled):
                parent_failure = batch.parent_failed
                break
        if task.parent_task_id is not None and (
            had_attempt_capacity or productive_attempts_used or consecutive_budget_overruns
        ):
            count = await self._work_package_escalation_count(task_id)
            if count < policy.get("max_escalations", self.max_escalations):
                outcome = await self._escalate_work_package(
                    task, plan, await self._resolve_profile(escalation.id, project=task.project), worktree, packages[0],
                    f"Retry failed Advisor response: {resume_advisor['error']}" if resume_advisor
                    else "parent_validation_failed" if parent_failure
                    else output_limit_reason or (detect_stall(history).reason if detect_stall(history) else "local_attempts_exhausted"), history,
                    escalation_count=count, coder_expert=coder_expert,
                )
                if outcome == "retry":
                    return await self.run(task_id, history)
                if outcome == "replan":
                    replanned = await self._prepare_technical_plan(task, plan, worktree)
                    if isinstance(replanned, PlanRevision):
                        return await self.run(task_id, [])
                    return "blocked" if replanned == "blocked" else "failed"
                if outcome in {"blocked", "awaiting_parent_validation_approval"}:
                    return outcome
            else:
                async with self.session_factory() as session:
                    session.add(Event(task_id=task.id, type="execution.retry_limit_reached", payload={
                        "profile": selected_profile.name,
                        "advisor_reviews": count,
                        "advisor_limit": policy.get("max_escalations", self.max_escalations),
                        "reason": f"Execution attempts were unsuccessful. Advisor consultation limit reached "
                                  f"({count}/{policy.get('max_escalations', self.max_escalations)}); "
                                  "no further Advisor review was requested.",
                    }))
                    await session.commit()
        return "failed"

    async def _publish_delivery(self, task: Task, plan: PlanRevision, worktree: Checkout, checkpoint: str) -> None:
        async with self.session_factory() as session:
            deliveries = [(task, plan.metadata_json.get("delivery"))]
            if task.parent_task_id:
                deliveries = [(task, plan.metadata_json.get("child_delivery"))]
                parent = await session.get(Task, task.parent_task_id)
                if parent is None:
                    raise DeliveryError("delivery task is missing")
                unfinished = await session.scalar(select(Task.id).where(
                    Task.parent_task_id == parent.id, Task.id != task.id,
                    Task.superseded_at.is_(None), Task.status != TaskStatus.DONE,
                ).limit(1))
                if unfinished is None:
                    if parent_plan := await final_parent_plan(session, task, plan):
                        deliveries.append((parent, parent_plan.metadata_json.get("delivery")))
            for owner, raw in deliveries:
                if not raw:
                    continue
                try:
                    await archive_delivery(session, owner, worktree.path, self.artifact_root,
                                           checkpoint, DeliveryContract.model_validate(raw))
                except DeliveryError as error:
                    session.add(Event(task_id=task.id, type="delivery.failed",
                                      payload={"reason": str(error), "delivery_task_id": owner.id}))
                    await session.commit()
                    raise
                await session.commit()

    async def _restore_for_technical_replan(
        self, task: Task, workspace: GitWorkspace, worktree: Checkout, base_ref: str | None,
    ) -> None:
        async with self.session_factory() as session:
            requested = await session.scalar(select(Event).where(
                Event.task_id == task.id, Event.type == "task.technical_replan.requested"
            ).order_by(Event.sequence.desc()).limit(1))
            restored = await session.scalar(select(Event.sequence).where(
                Event.task_id == task.id, Event.type == "git.technical_replan_restored"
            ).order_by(Event.sequence.desc()).limit(1))
            checkpoint = await session.scalar(select(Attempt.checkpoint_sha).where(
                Attempt.task_id == task.id, Attempt.outcome == "verified",
                Attempt.checkpoint_sha.is_not(None),
            ).order_by(Attempt.number.desc()).limit(1))
        if requested is None or (restored is not None and restored > requested.sequence):
            return
        target = checkpoint or base_ref or await workspace._git(
            "merge-base", "HEAD", workspace.integration_branch, cwd=worktree.path
        )
        head, archive = await workspace.archive_and_restore(
            worktree, target,
            self.artifact_root / task.id / f"technical-replan-{requested.sequence}.patch",
        )
        async with self.session_factory() as session:
            current = await self._require_running(session, task.id, lock=True)
            current.checkpoint_sha = target or head
            session.add(Event(task=current, type="git.technical_replan_restored", payload={
                "request_sequence": requested.sequence,
                "previous_head": head,
                "checkpoint": target or head,
                "archive": archive,
            }))
            await session.commit()

    async def _prepare_technical_plan(
        self, task: Task, feature_plan: PlanRevision, worktree: Checkout,
    ) -> PlanRevision | str | None:
        """Resolve a feature outcome into ordered internal execution slices."""
        feature_source = feature_plan.metadata_json.get("feature_task")
        if feature_source is None:
            current = feature_plan.metadata_json["implementation_tasks"][0]
            feature_source = {
                name: current[name]
                for name in FeatureTask.model_fields
                if name in current
            }
        feature = FeatureTask.model_validate(feature_source)
        async with self.session_factory() as session:
            record = await session.scalar(select(AgentProfileRecord).where(
                AgentProfileRecord.name == "technical-plan"
            ))
            replan_request = await session.scalar(select(Event).where(
                Event.task_id == task.id, Event.type == "task.technical_replan.requested"
            ).order_by(Event.sequence.desc()).limit(1))
            replan_plan = await session.scalar(select(PlanRevision).where(
                PlanRevision.task_id == task.id,
                PlanRevision.revision == replan_request.payload["previous_revision"],
            )) if replan_request and replan_request.payload.get("feature_revision") == feature_plan.revision else None
            answer = await session.scalar(select(Event).where(
                Event.task_id == task.id, Event.type == "planning.technical.answer",
            ).order_by(Event.sequence.desc()).limit(1))
            predecessors = list((await session.scalars(select(Task).where(
                Task.parent_task_id == task.parent_task_id,
                Task.subtask_position < task.subtask_position,
                Task.status == TaskStatus.DONE,
                Task.superseded_at.is_(None),
            ).order_by(Task.subtask_position))).all())
            implementation_target = await implementation_planning_target(
                session,
            )
        verified_predecessors = [
            {"task_id": previous.id, "title": previous.title, "outcome": previous.goal, "checkpoint": previous.checkpoint_sha}
            for previous in predecessors if previous.checkpoint_sha
        ]
        if record is None:
            raise RuntimeError("technical planning profile is missing")
        profile = await self._resolve_profile(record.id, project=task.project)
        profile = replace(profile, tools=tuple(
            tool for tool in profile.tools if tool in {"read", "grep", "find", "ls"}
        ))
        handoff = json.dumps({
            "approved_parent_brief": feature_plan.brief_markdown,
            "approved_delivery": feature_plan.metadata_json.get("delivery"),
            "approved_feature": feature.model_dump(),
            "verified_predecessors": verified_predecessors,
            "user_answer": answer.payload if answer else None,
            "technical_replan": ({
                "previous_plan": replan_plan.plan_markdown,
                "completed_slices": [
                    {"id": item.get("id"), "title": item.get("title")}
                    for item in (replan_plan.metadata_json.get("technical_packages") or [])[
                        :int(replan_request.payload.get("completed_slices", 0))
                    ]
                ],
                "last_validation_failure": (await self._latest_validation_feedback(task.id) or "")[-3000:],
                "user_note": replan_request.payload.get("note"),
                "instruction": "Use the user's note to focus the remaining work. Plan from the restored verified checkout. Preserve completed slices; replace the unfinished technical slices.",
            } if replan_plan else None),
            "instruction": (
                "Plan only this approved feature on the current checkout. Return one or more ordered technical "
                "execution slices. Split now if necessary; slices are internal to this child Task and must not "
                "need later sub-splitting. Together they must preserve the approved objective, interfaces, "
                "constraints, and acceptance criteria. Trace every caller of each changed interface and list "
                "the expected affected files. File scope is guidance; necessary divergences are recorded as "
                "non-blocking warnings on the parent."
            ),
        }, ensure_ascii=False)
        async with self.session_factory() as session:
            await self._require_running(session, task.id)
            session.add(Event(
                task_id=task.id,
                type="planning.technical.started",
                payload={
                    "feature_id": feature.id,
                    "profile": profile.name,
                    "model": profile.resolved_model.external_id if profile.resolved_model else profile.model,
                },
            ))
            await session.commit()
        last_response_event = 0.0

        async def publish(provider_event: dict[str, Any]) -> None:
            nonlocal last_response_event
            if provider_event.get("type") in TASK_AGENT_EVENTS:
                async with self.session_factory() as session:
                    await record_agent_event(session, task.id, provider_event, artifact_root=self.artifact_root)
                return
            if provider_event.get("type") == "agent.selected":
                async with self.session_factory() as session:
                    await record_agent_selection(session, task.id, provider_event["payload"])
                return
            if provider_event.get("type") == "model.usage":
                async with self.session_factory() as session:
                    await record_model_usage(session, task.id, provider_event["payload"])
                return
            async with self.session_factory() as session:
                await self._require_running(session, task.id)
            activity = _planning_activity(provider_event)
            if activity is None:
                return
            event_type, payload = activity
            if event_type == "planning.drafting":
                now = monotonic()
                if now - last_response_event < 30:
                    return
                last_response_event = now
                event_type = "planning.technical.responding"
            else:
                event_type = event_type.replace("planning.", "planning.technical.", 1)
            async with self.session_factory() as session:
                session.add(Event(task_id=task.id, type=event_type, payload=payload))
                await session.commit()

        async def retry(payload: dict[str, Any]) -> None:
            async with self.session_factory() as session:
                await self._require_running(session, task.id)
                session.add(Event(task_id=task.id, type="planning.technical.package_retry", payload=payload))
                await session.commit()

        try:
            result = await Planner(self.provider, profile).plan(PlanningRequest(
                task.project, task.title, task.goal,
                f"{task.id}-technical-plan-{feature_plan.revision}",
                handoff=handoff, technical_plan=True, repository_path=str(worktree.path),
                implementation_target=implementation_target,
            ), on_event=publish, on_retry=retry)
            if isinstance(result, PlanningQuestion):
                async with self.session_factory() as session:
                    current = await self._require_running(session, task.id, lock=True)
                    current.planning_question = {"text": result.text}
                    session.add(Event(task=current, type="planning.technical.question", payload={"question": result.text}))
                    await session.commit()
                return "blocked"
            packages = result.metadata.implementation_tasks
            if not packages or any(not isinstance(package, ImplementationTask) for package in packages):
                raise PlanningError("technical plan did not return complete execution slices")
            if [package.position for package in packages] != list(range(len(packages))):
                raise PlanningError("technical slices are not zero-based and ordered")
            packages = [package.model_copy(update={
                "constraints": list(dict.fromkeys([*feature.constraints, *package.constraints])),
            }) for package in packages]
            last = packages[-1]
            packages[-1] = last.model_copy(update={
                "interfaces": list(dict.fromkeys([*feature.interfaces, *last.interfaces])),
                "done_when": list(dict.fromkeys([*feature.done_when, *last.done_when])),
            })
        except (PlanningError, ValueError) as error:
            async with self.session_factory() as session:
                await self._require_running(session, task.id, lock=True)
                session.add(Event(task_id=task.id, type="planning.technical.failed", payload={"error": str(error)[:1000]}))
                await session.commit()
            return None
        async with self.session_factory() as session:
            current = await self._require_running(session, task.id, lock=True)
            revision_number = int(await session.scalar(
                select(func.coalesce(func.max(PlanRevision.revision), 0) + 1).where(
                    PlanRevision.task_id == task.id
                )
            ) or 1)
            revision = PlanRevision(
                task=current,
                revision=revision_number,
                brief_markdown=feature_plan.brief_markdown,
                plan_markdown=result.plan_markdown,
                metadata_json={
                    **feature_plan.metadata_json,
                    "implementation_tasks": [packages[0].model_dump()],
                    "technical_packages": [package.model_dump() for package in packages],
                    "technical_package_index": 0,
                    "skills": result.metadata.skills,
                    "packages": result.metadata.packages,
                    "feature_task": feature.model_dump(),
                    "technical_brief": result.brief_markdown,
                    "verified_predecessors": verified_predecessors,
                    "planner_profile": {
                        "name": profile.name,
                        "provider": record.provider,
                        "model": profile.resolved_model.external_id if profile.resolved_model else profile.model,
                        "effort": profile.effort,
                        "tools": list(profile.tools),
                    },
                    "model_runtime": model_runtime_evidence(profile),
                },
                approved_at=datetime.now(UTC),
            )
            current.approved_plan_revision = revision.revision
            current.version += 1
            session.add_all([revision, Event(
                task=current,
                type="planning.technical.completed",
                payload={"revision": revision.revision, "slices": len(packages)},
            )])
            await session.commit()
            return revision

    async def _advance_technical_slice(
        self, task_id: str, plan: PlanRevision, previous_attempt: int,
    ) -> PlanRevision | None:
        slices = plan.metadata_json.get("technical_packages") or []
        index = int(plan.metadata_json.get("technical_package_index", 0))
        next_index = index + 1
        if not isinstance(slices, list) or next_index >= len(slices):
            return None
        async with self.session_factory() as session:
            current = await self._require_running(session, task_id, lock=True)
            revision_number = int(await session.scalar(
                select(func.coalesce(func.max(PlanRevision.revision), 0) + 1).where(
                    PlanRevision.task_id == task_id
                )
            ) or 1)
            revision = PlanRevision(
                task=current,
                revision=revision_number,
                brief_markdown=plan.brief_markdown,
                plan_markdown=plan.plan_markdown,
                metadata_json={
                    **plan.metadata_json,
                    "implementation_tasks": [slices[next_index]],
                    "technical_package_index": next_index,
                },
                approved_at=datetime.now(UTC),
            )
            current.approved_plan_revision = revision_number
            current.stage = TaskStage.IMPLEMENTING
            current.version += 1
            session.add_all([
                revision,
                Event(
                    task=current,
                    type="planning.technical.slice_advanced",
                    payload={
                        "revision": revision_number,
                        "slice": next_index,
                        "total_slices": len(slices),
                        "previous_attempt": previous_attempt,
                    },
                ),
            ])
            await session.commit()
            return revision

    async def _work_package_escalation_count(self, task_id: str) -> int:
        async with self.session_factory() as session:
            retry = await session.scalar(
                select(Event.created_at)
                .where(Event.task_id == task_id, Event.type == "task.retry.started")
                .order_by(Event.sequence.desc())
                .limit(1)
            )
            query = select(func.count(Escalation.id)).where(
                Escalation.task_id == task_id,
                Escalation.reason == "work_package",
            )
            if retry is not None:
                query = query.where(Escalation.created_at >= retry)
            return int(await session.scalar(query) or 0)

    async def _latest_failed_validations(self, task_id: str) -> list[ValidationRun]:
        async with self.session_factory() as session:
            latest_verified = await session.scalar(select(func.coalesce(func.max(Attempt.number), 0)).where(
                Attempt.task_id == task_id, Attempt.outcome == "verified",
            ))
            latest = await session.scalar(select(ValidationRun).join(Attempt, ValidationRun.attempt_id == Attempt.id).where(
                ValidationRun.task_id == task_id, ValidationRun.exit_code != 0,
                Attempt.number > latest_verified,
            ).order_by(ValidationRun.id.desc()).limit(1))
            if latest is None:
                return []
            return list(await session.scalars(select(ValidationRun).where(
                ValidationRun.task_id == task_id, ValidationRun.attempt_id == latest.attempt_id,
                ValidationRun.exit_code != 0,
            ).order_by(ValidationRun.id)))

    async def _latest_validation_feedback(self, task_id: str) -> str | None:
        runs = await self._latest_failed_validations(task_id)
        return _validation_feedback([
            {"command": run.command, "exit_code": run.exit_code, "classification": run.classification,
             "summary": run.summary, "artifact_path": run.artifact_path} for run in runs
        ]) if runs else None

    async def _escalation_count(self, task_id: str) -> int:
        async with self.session_factory() as session:
            return int(await session.scalar(select(func.count(Escalation.id)).where(
                Escalation.task_id == task_id,
            )) or 0)

    async def _coding_decision(self, task_id: str) -> Event | None:
        async with self.session_factory() as session:
            return await session.scalar(select(Event).where(
                Event.task_id == task_id,
                Event.type.in_((
                    "escalation.agent_selected", "escalation.package_revised", "advisor.worker_selected", "planning.technical.completed",
                    "planning.technical.slice_advanced", "task.retry.started",
                    "task.rework.started", "task.technical_replan.requested",
                )),
            ).order_by(Event.sequence.desc()).limit(1))

    async def _coding_profile_id(
        self, task_id: str, implementation: AgentProfileRecord,
        coder_expert: AgentProfileRecord | None,
    ) -> int:
        routing = await self._coding_decision(task_id)
        if routing and routing.type == "escalation.agent_selected":
            if coder_expert is None:
                raise RuntimeError("selected coder-expert profile is unavailable")
            return coder_expert.id
        return implementation.id

    async def _select_expert(self, task_id: str, coder_expert: AgentProfileRecord, reason: str = "Worker loop", strategy: str = "approved_plan") -> bool:
        async with self.session_factory() as session:
            task = await self._require_running(session, task_id, lock=True)
            expert = await session.get(AgentProfileRecord, coder_expert.id)
            if expert is None or not expert.active or expert.available_model_id is None:
                return False
            task.stage = TaskStage.IMPLEMENTING
            previous_attempt = int(await session.scalar(select(func.coalesce(func.max(Attempt.number), 0)).where(Attempt.task_id == task_id)) or 0)
            session.add(Event(task=task, type="escalation.agent_selected", payload={
                "profile": expert.name, "profile_id": expert.id, "reason": reason,
                "previous_attempt": previous_attempt, "strategy": strategy,
            }))
            await session.commit()
            return True

    async def _advisor_response(
        self, task: Task, profile: AgentProfile, instruction: str, checkout: Checkout,
        session_id: str, escalation_id: int, validate: Callable[[str], Any],
    ) -> Any | None:
        response_limit = profile.execution_policy.get("max_attempts", 3)
        original_instruction = instruction
        step_handler = self._pi_step_handler(task.id)
        for response_attempt in range(response_limit):
            async def publish(event):
                if event.get("type") in {"agent.execution_completed", "agent.execution_failed"}:
                    event["payload"]["retry"] = response_attempt > 0
                await step_handler(event)
            try:
                result = await self.provider.run(
                    profile, instruction, str(checkout.path),
                    session_id + (f"-correction-{response_attempt}" if response_attempt else ""),
                    on_event=publish,
                )
                return validate(result.output)
            except (TaskStopRequested, ExecutionBudgetExceeded):
                raise
            except (ValueError, RuntimeError) as error:
                retry_format = isinstance(error, ValueError) and response_attempt + 1 < response_limit
                async with self.session_factory() as session:
                    record = await session.get(Escalation, escalation_id)
                    session.add(Event(task_id=task.id, type="advisor.response_rejected" if retry_format else "escalation.failed", payload={
                        "error": str(error)[:2_000], "response_attempt": response_attempt + 1,
                        "response_limit": response_limit,
                    }))
                    if not retry_format:
                        record.status = "failed"
                        record.diagnosis = str(error)[:2_000]
                    await session.commit()
                if isinstance(error, InterventionRequired):
                    raise
                if not retry_format:
                    return None
                instruction = original_instruction + "\nYour previous response was rejected by contract validation: " + str(error)[:4_000] + "\nCorrect the metadata and regenerate the entire JSON response. CARLO will not infer edits or repair the plan for you."

    async def _escalate_work_package(
        self, task: Task, plan: PlanRevision, profile: AgentProfile,
        checkout: Checkout, package: dict[str, Any], reason: str,
        history: list[AttemptSignal], *,
        escalation_count: int = 0,
        coder_expert: AgentProfileRecord | None = None,
    ) -> str:
        workspace = GitWorkspace(checkout.path, task.project.integration_branch)
        diff = await workspace._git("diff", "HEAD", "--", cwd=checkout.path)
        status = await workspace._git("status", "--short", cwd=checkout.path)
        validations = await self._latest_failed_validations(task.id)
        async with self.session_factory() as session:
            parent_plan = await final_parent_plan(session, task, plan)
            parent_commands = (
                parent_plan.metadata_json.get("validation_commands") or task.project.validation_commands
            ) if parent_plan else []
            inherited_failures = {run.command for run in validations if run.command in parent_commands}
            outside = (await session.scalars(select(Event).where(
                Event.task_id == task.id,
                Event.type == "execution.outside_package_read",
            ))).all()
            attempts = list(await session.scalars(select(Attempt).where(Attempt.task_id == task.id).order_by(Attempt.number.desc()).limit(6)))
            evidence = {
                "attempts": [{"number": item.number, "profile_id": item.profile_id,
                              "outcome": item.outcome, "progress": item.progress} for item in reversed(attempts)],
                "package": package,
                "reason": reason,
                "diff": diff[:16_000],
                "git_status": status[:2_000],
                "test_errors": [{"command": run.command, "exit_code": run.exit_code,
                                 "classification": run.classification, "output": run.summary,
                                 "artifact_path": run.artifact_path,
                                 **({"plan_task_id": parent_plan.task_id, "plan_revision": parent_plan.revision}
                                    if parent_plan and run.command in inherited_failures else {})}
                                for run in validations],
                "outside_reads": [event.payload.get("path") for event in outside[-40:]],
                "history": [asdict(item) for item in history],
            }
            record = Escalation(task_id=task.id, reason="work_package", evidence=evidence)
            session.add_all([record, Event(task_id=task.id, type="escalation.started", payload={"reason": reason})])
            await session.commit()
            escalation_id = record.id
        package_example = work_package_example()
        package_example["budget"]["max_tool_calls"] = package.get("budget", {}).get("max_tool_calls", 30)
        instruction = (
            "Diagnose this failed technical slice. Return JSON with action revise, replan, escalate, or blocked; "
            "for revise include one complete package under \"package\"; include diagnosis. "
            "Distinguish an incomplete plan from an implementation loop. Missing necessary wiring, files, "
            "dependencies or verification steps are plan gaps: inspect the current checkout, decide whether "
            "the work is required, then use revise or replan and return execution to the implementation profile. "
            "A plan gap or reaching the attempt limit alone is not an expert escalation. "
            "Use escalate only when the Worker repeats unsuccessful approaches to already-planned work "
            "without finding a solution; explain the loop in diagnosis. Do not include a package for escalate. "
            "Reported progress and different changes must be considered before calling this a loop. "
            "The Advisor decides the diagnosis; CARLO routes revise/replan to Worker and escalate to coder-expert. "
            "Skipped tests are unverified. Inspect their skip conditions and exercise the real test before "
            "declaring the host unable to run it; do not replace required checks with automatic skips. "
            "Use replan when this slice was undersized or would need to be split. "
            "Never split this slice: a replan must regenerate the technical plan for the whole approved child. "
            "Preserve the approved objective, "
            "interfaces, constraints, and acceptance criteria of the parent. "
            "Scope divergences are warnings recorded on the parent, not approval blockers. "
            "You may revise the technical approach, file list and verification when needed; explain divergences. "
            "Existing uncommitted changes were generated by earlier attempts and may be corrected or "
            "reverted without human approval, including removing their out-of-scope additions. "
            "Failing tests are not a human blocker. Use blocked only for a missing product decision, "
            "credential, or external dependency. Scope expansion alone is not a human blocker. "
            "Keep the planning estimate within the package schema limit. "
            "Every edit/create file must have exactly one changes instruction. "
            "Read-only files must not appear in changes; choose edit if changes may be needed. "
            "Every revised package must match exactly this shape, with no other fields:\n"
            + json.dumps(package_example)
            + "\n"
            + json.dumps(evidence)
        )
        if inherited_failures:
            profile = replace(profile, tools=tuple(
                tool for tool in profile.tools if tool in {"read", "grep", "find", "ls"}
            ))
            instruction += (
                '\nThe marked checks come from the parent revision. Changing the child package cannot replace them. '
                'When those checks need repair, return {"action":"revise_parent_validation","diagnosis":"why this '
                'failed and how the replacement preserves the acceptance criteria","changes":[{"before":"exact '
                'failing parent command","after":"corrected command"}]}. The user reviews these changes before '
                'they run. Keep the same checks and deliverables. If the commands are valid and the code needs '
                'fixing, revise the child package as usual.'
            )
        def validate(response: str):
            output = _json_object(response, "action")
            if output["action"] == "revise_parent_validation" and parent_plan and inherited_failures:
                metadata = amend_validation_commands(
                    parent_plan, parent_commands, output.get("changes"), inherited_failures,
                    output.get("diagnosis"), task.id,
                )
                return output, metadata
            if not isinstance(output.get("action"), str) or output["action"] not in {"revise", "replan", "escalate", "blocked"}:
                raise ValueError("Advisor action must be revise, replan, escalate, or blocked")
            if output["action"] == "escalate" and (not isinstance(output.get("diagnosis"), str) or not output["diagnosis"].strip()):
                raise ValueError("Expert escalation requires a diagnosis explaining the Worker loop")
            if output["action"] == "escalate" and "package" in output:
                raise ValueError("Use revise for a changed work package and return it to Worker; escalate keeps the approved plan")
            changes = work_package_changes(package, output.get("package")) if output["action"] == "revise" else {}
            return output, changes

        response = await self._advisor_response(
            task, profile, instruction, checkout, f"{task.id}-work-package-escalation-{escalation_id}",
            escalation_id, validate,
        )
        if response is None:
            return "failed"
        output, changes = response
        action = output["action"]
        if action == "revise_parent_validation":
            assert parent_plan is not None
            async with self.session_factory() as session:
                current = await self._require_running(session, task.id, lock=True)
                parent = await session.get(Task, parent_plan.task_id, with_for_update=True)
                latest = await session.scalar(select(PlanRevision).where(
                    PlanRevision.task_id == parent.id,
                ).order_by(PlanRevision.revision.desc()).limit(1)) if parent else None
                record = await session.get(Escalation, escalation_id)
                if (parent is None or latest is None or current.superseded_at is not None
                        or current.approved_plan_revision != plan.revision
                        or parent.approved_plan_revision != parent_plan.revision
                        or (latest.approved_at is None
                            and not latest.metadata_json.get(AMENDMENT, {}).get("rejected_at"))):
                    record.status = "failed"
                    record.diagnosis = "The plan changed during Advisor review. Review the current revision."
                    await session.commit()
                    return "blocked"
                amendment = changes[AMENDMENT]
                amendment["child_revision"] = current.approved_plan_revision
                record.status = "completed"
                record.diagnosis = amendment["reason"]
                record.strategy = action
                proposal = PlanRevision(
                    task=parent, revision=latest.revision + 1, brief_markdown=parent_plan.brief_markdown,
                    plan_markdown=parent_plan.plan_markdown, metadata_json=changes,
                )
                parent.stage = current.stage = TaskStage.BLOCKED
                parent.version += 1
                current.version += 1
                details = {
                    "kind": AMENDMENT, "revision": proposal.revision, "child_id": current.id,
                    "parent_task_id": parent.id, "reason": amendment["reason"],
                }
                session.add_all([
                    proposal, Event(task=parent, type="plan.amendment_proposed", payload=details),
                    Event(task=current, type="advisor.parent_validation_proposed", payload=details),
                ])
                await session.commit()
            return "awaiting_parent_validation_approval"
        if action == "escalate":
            async with self.session_factory() as session:
                current = await self._require_running(session, task.id, lock=True)
                record = await session.get(Escalation, escalation_id)
                expert = await session.get(AgentProfileRecord, coder_expert.id) if coder_expert else None
                record.status = "completed"
                record.diagnosis = str(output["diagnosis"])[:2_000]
                record.strategy = "escalate"
                if expert is None or not expert.active or expert.available_model_id is None:
                    session.add(Event(task=current, type="escalation.human_required", payload={"reason": "Advisor requested expert help for a Worker loop, but coder-expert is not configured and active"}))
                    await session.commit()
                    return "blocked"
                previous_attempt = int(await session.scalar(select(func.coalesce(func.max(Attempt.number), 0)).where(Attempt.task_id == task.id)) or 0)
                session.add(Event(task=current, type="escalation.agent_selected", payload={
                    "profile": expert.name, "profile_id": expert.id, "reason": record.diagnosis,
                    "previous_attempt": previous_attempt,
                }))
                await session.commit()
            return "retry"
        if action == "replan":
            async with self.session_factory() as session:
                record = await session.get(Escalation, escalation_id)
                record.status = "completed"
                record.diagnosis = str(output.get("diagnosis", ""))[:2_000]
                record.strategy = action
                session.add(Event(
                    task_id=task.id,
                    type="planning.technical.replan_requested",
                    payload={"reason": record.diagnosis},
                ))
                await session.commit()
            return "replan"
        revised = output.get("package") if action == "revise" else None
        automatic = action == "revise"
        async with self.session_factory() as session:
            current = await self._require_running(session, task.id, lock=True)
            record = await session.get(Escalation, escalation_id)
            record.status = "completed"
            record.diagnosis = str(output.get("diagnosis", ""))[:2_000]
            record.strategy = action
            if action == "blocked":
                session.add(Event(task=current, type="escalation.human_required", payload={"reason": record.diagnosis}))
                await session.commit()
                return "blocked"
            revision = int(await session.scalar(select(func.coalesce(func.max(PlanRevision.revision), 0) + 1).where(
                PlanRevision.task_id == task.id,
            )) or 1)
            previous_attempt = int(await session.scalar(select(func.coalesce(func.max(Attempt.number), 0)).where(
                Attempt.task_id == task.id,
            )) or 0)
            metadata = {**plan.metadata_json, "implementation_tasks": [revised] if revised else output.get("packages", []), "escalation_source": escalation_id}
            amendment = PlanRevision(
                task=current, revision=revision, brief_markdown=plan.brief_markdown,
                plan_markdown=plan.plan_markdown, metadata_json=metadata,
                approved_at=datetime.now(UTC) if automatic else None,
            )
            if automatic:
                current.approved_plan_revision = revision
            else:
                current.stage = TaskStage.BLOCKED
            current.version += 1
            session.add_all([amendment, Event(task=current,
                type="escalation.package_revised" if automatic else "escalation.approval_required",
                payload={
                    "revision": revision, "action": action, "automatic": automatic,
                    "previous_attempt": previous_attempt,
                },
            )])
            if changes:
                session.add_all(_scope_warning_events(current, {
                    "kind": "technical_revision", "revision": revision,
                    "summary": str(output.get("diagnosis", "Technical plan revised")),
                    "changed_fields": list(changes), "changes": changes,
                }))
            await session.commit()
        return "retry" if automatic else "blocked"

    async def _record_outside_read(self, task_id: str, attempt: int, path: str) -> None:
        async with self.session_factory() as session:
            session.add(Event(task_id=task_id, type="execution.outside_package_read", payload={"attempt": attempt, "path": path}))
            await session.commit()

    async def _record_soft_tool_budget(
        self, task_id: str, attempt: int, tool_calls: int, estimated_tool_calls: int, soft_limit: int = 100,
    ) -> None:
        async with self.session_factory() as session:
            session.add(Event(
                task_id=task_id,
                type="execution.soft_tool_budget_exceeded",
                payload={
                    "attempt": attempt,
                    "tool_calls": tool_calls,
                    "soft_limit": soft_limit,
                    "estimated_tool_calls": estimated_tool_calls,
                },
            ))
            await session.commit()

    async def _record_session_metrics(self, task_id: str, attempt: int, summary: dict[str, Any]) -> None:
        async with self.session_factory() as session:
            session.add(Event(task_id=task_id, type="execution.session_metrics", payload={"attempt": attempt, **summary}))
            await session.commit()

    async def _mark_attempt_outcome(
        self,
        task_id: str,
        attempt_id: int,
        outcome: str,
        reason: str,
        *,
        emit_event: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        async with self.session_factory() as session:
            await self._require_running(session, task_id, lock=True)
            attempt = await session.get(Attempt, attempt_id)
            if attempt is not None:
                attempt.outcome = outcome
            if emit_event:
                session.add(Event(
                    task_id=task_id,
                    type=f"execution.{outcome}",
                    payload={"reason": reason[:500], **(details or {})},
                ))
            await session.commit()

    async def _record_context_pack_replan(self, task_id: str, error: ContextPackError) -> None:
        payload: dict[str, Any] = {"reason": str(error)[:500]}
        if isinstance(error, ContextPackBudgetExceeded):
            payload.update(
                estimated_tokens=error.estimated_tokens,
                budget_tokens=error.max_tokens,
            )
        async with self.session_factory() as session:
            session.add(Event(task_id=task_id, type="context_pack.replan_required", payload=payload))
            await session.commit()

    async def _context(
        self, task_id: str
    ) -> tuple[Task, PlanRevision, AgentProfileRecord, AgentProfileRecord, AgentProfileRecord | None]:
        async with self.session_factory() as session:
            task = await session.get(Task, task_id)
            if task is None or task.approved_plan_revision is None:
                raise RuntimeError("task has no approved plan")
            plan = await session.scalar(
                select(PlanRevision).where(
                    PlanRevision.task_id == task_id,
                    PlanRevision.revision == task.approved_plan_revision,
                )
            )
            profiles = {
                profile.name: profile
                for profile in (
                    await session.scalars(
                        select(AgentProfileRecord).where(
                            AgentProfileRecord.name.in_(
                                ("implementation", "advisor", "coder-expert")
                            )
                        )
                    )
                ).all()
            }
            if plan is None or not {"implementation", "advisor"}.issubset(profiles):
                raise RuntimeError("plan or agent profiles are missing")
            return (
                task,
                plan,
                profiles["implementation"],
                profiles["advisor"],
                profiles.get("coder-expert"),
            )

    async def _resolve_profile(
        self,
        profile_id: int,
        extra_skills: tuple[str, ...] = (),
        *, project: Project | None = None,
    ) -> AgentProfile:
        async with self.session_factory() as session:
            record = await session.get(AgentProfileRecord, profile_id)
            if record is None:
                raise RuntimeError("agent profile is missing")
            if not record.active:
                raise RuntimeError("agent profile is inactive")
            return await resolve_agent_profile(
                session,
                record,
                self.credential_cipher,
                extra_skills=extra_skills,
                project=project,
                default_tools=IMPLEMENTATION_TOOLS,
            )

    async def _record_model_runtime(
        self, task_id: str, evidence: dict[str, Any] | None
    ) -> None:
        if evidence is None:
            return
        async with self.session_factory() as session:
            session.add(
                Event(task_id=task_id, type="model.runtime_selected", payload=evidence)
            )
            await session.commit()

    async def _next_attempt_number(self, task_id: str) -> int:
        async with self.session_factory() as session:
            maximum = await session.scalar(
                select(func.coalesce(func.max(Attempt.number), 0)).where(
                    Attempt.task_id == task_id
                )
            )
            return int(maximum or 0) + 1

    async def _rework_context(self, task_id: str) -> tuple[int, int, bool]:
        async with self.session_factory() as session:
            event = await session.scalar(
                select(Event)
                .where(
                    Event.task_id == task_id,
                    Event.type.in_(("task.rework.started", "task.retry.started")),
                )
                .order_by(Event.sequence.desc())
                .limit(1)
            )
            if event is None:
                return 0, 0, False
            return (
                int(event.payload.get("cycle", 0)),
                int(event.payload["previous_attempt"]),
                event.type == "task.retry.started"
                and not event.payload.get("fresh_checkout", False),
            )

    async def _start_attempt(
        self, task_id: str, profile_id: int, number: int, instruction: str,
        provider_session_id: str | None = None,
        *, slice_title: str | None = None, base_checkpoint: str | None = None,
    ) -> int:
        async with self.session_factory() as session:
            task = await self._require_running(session, task_id, lock=True)
            task.active_profile_id = profile_id
            task.stage = TaskStage.IMPLEMENTING
            attempt = Attempt(
                task_id=task_id,
                number=number,
                profile_id=profile_id,
                provider_session_id=provider_session_id or f"{task_id}-implementation-{number}",
                instruction=instruction,
                progress={key: value for key, value in {
                    "slice_title": slice_title, "base_checkpoint": base_checkpoint,
                }.items() if value},
            )
            session.add_all(
                [attempt, Event(task=task, type="implementation.attempt_started", payload={"number": number})]
            )
            await session.commit()
            return attempt.id

    def _pi_step_handler(self, task_id: str):
        """Stream Pi step events into the events table for live UI visibility."""

        async def on_event(event: dict) -> None:
            kind = event.get("type")
            if kind in TASK_AGENT_EVENTS:
                async with self.session_factory() as session:
                    await record_agent_event(session, task_id, event, artifact_root=self.artifact_root)
                return
            if kind == "agent.selected":
                async with self.session_factory() as session:
                    await record_agent_selection(session, task_id, event["payload"])
                return
            if kind == "model.usage":
                async with self.session_factory() as session:
                    await record_model_usage(session, task_id, event["payload"])
                return
            if kind == "command_watchdog":
                async with self.session_factory() as session:
                    await self._require_running(session, task_id)
                    session.add(Event(task_id=task_id, type=f"execution.command_{event['kind']}", payload={
                        key: event[key] for key in ("pid", "owner_pid", "timeout_seconds", "command", "background") if key in event
                    }))
                    await session.commit()
                return
            summary: str | None = None
            if isinstance(event.get("output"), str) and event["output"].strip():
                summary = event["output"].strip()
            message = event.get("message")
            if isinstance(message, dict):
                if message.get("stopReason") == "error" and isinstance(
                    message.get("errorMessage"), str
                ):
                    summary = message["errorMessage"]
                elif isinstance(message.get("content"), list):
                    for part in message["content"]:
                        if not isinstance(part, dict):
                            continue
                        text = part.get("text") or part.get("reasoning")
                        if isinstance(text, str) and text.strip():
                            summary = text.strip()
                            break
            if summary is None and kind != "agent_end":
                return
            async with self.session_factory() as session:
                task = await session.get(Task, task_id)
                if task is None or task.status != TaskStatus.IN_PROGRESS:
                    raise TaskStopRequested()
                session.add(
                    Event(
                        task_id=task_id,
                        type="pi.step",
                        payload={"kind": kind, "summary": (summary or "").replace("\x00", "")},
                    )
                )
                await session.commit()

        return on_event

    async def _validate(
        self,
        task: Task,
        plan: PlanRevision,
        worktree: Checkout,
        attempt_id: int,
        attempt_number: int,
    ) -> ValidationBatch:
        parent_plan = None
        parent_commands: list[str] = []
        if task.parent_task_id is None:
            commands = plan.metadata_json.get("validation_commands") or task.project.validation_commands
        else:
            packages = plan.metadata_json.get("implementation_tasks") or []
            commands = list(packages[0].get("verification", {}).get("commands", [])) if len(packages) == 1 else []
            slices = plan.metadata_json.get("technical_packages") or []
            if plan.metadata_json.get("technical_package_index", 0) >= len(slices) - 1:
                if raw := plan.metadata_json.get("child_delivery"):
                    delivery = DeliveryContract.model_validate(raw)
                    commands += delivery.commands + delivery.integration_commands
            async with self.session_factory() as session:
                parent_plan = await final_parent_plan(session, task, plan)
            if parent_plan:
                parent_commands = parent_plan.metadata_json.get("validation_commands") or task.project.validation_commands
                replacements = parent_plan.metadata_json.get(AMENDMENT, {}).get("replacements", {})
                commands = [replacements.get(command, command) for command in commands] + parent_commands
            commands = list(dict.fromkeys(commands))
        if not commands:
            return ValidationBatch(
                False,
                ValidationSnapshot(1, 0),
                fingerprint(1, "no validation commands declared"),
                "No validation commands declared",
            )
        failures = 0
        completed = 0
        summaries: list[dict] = []
        for index, command in enumerate(commands, start=1):
            owner = parent_plan if parent_plan and command in parent_commands else plan
            provenance = {"plan_task_id": owner.task_id, "plan_revision": owner.revision}
            workspace = GitWorkspace(worktree.path, task.project.integration_branch)
            source_tree = await workspace.tree_hash(worktree)
            command_key = _validation_command_key(command)
            artifact = self.artifact_root / task.id / f"attempt-{attempt_number}" / f"validation-{index}.log"
            artifact.parent.mkdir(parents=True, exist_ok=True)
            async with self.session_factory() as session:
                prior_events = (await session.scalars(select(Event).where(
                    Event.task_id == task.id, Event.type == "validation.completed",
                    or_(
                        Event.payload["command_key"].astext == command_key,
                        Event.payload["command_key"].astext.is_(None),
                    ),
                    Event.payload["classification"].astext.in_(("TIMED_OUT", "REPEAT_PREVENTED")),
                ).order_by(Event.sequence.desc()))).all()
                prior_timeout = next((event for event in prior_events if (
                    _validation_command_key(event.payload["command"]) if event.payload.get("command")
                    else event.payload.get("command_key")
                ) == command_key), None)
                prior_tree = (prior_timeout.payload.get("result_tree") or prior_timeout.payload.get("source_tree")) if prior_timeout else None
                if prior_timeout and prior_tree not in (None, source_tree):
                    prior_timeout = None
                run = ValidationRun(
                    task_id=task.id, attempt_id=attempt_id, command=command,
                    exit_code=None, classification="RUNNING", summary="Validation running",
                    failure_count=None,
                )
                session.add(run)
                await session.flush()
                validation_id = run.id
                if artifact.exists():
                    artifact = artifact.with_name(f"validation-{index}-run-{validation_id}.log")
                artifact.write_text("")
                run.artifact_path = str(artifact)
                session.add(Event(task_id=task.id, type="validation.repeat_prevented" if prior_timeout else "validation.started", payload={
                    **provenance,
                    "command": command, "attempt": attempt_number, "index": index,
                    "timeout_seconds": VALIDATION_TIMEOUT_SECONDS, "artifact_path": str(artifact),
                    "source_tree": source_tree,
                    "command_key": command_key,
                }))
                await session.commit()
            cancelled = False
            test_results = []
            cleanup_warnings = []
            cleanup_failed = False
            project_report_start: int | None = None
            project_report_end: int | None = None
            try:
                if prior_timeout:
                    output = (
                        "CARLO: command not rerun after a previous timeout. "
                        + ("The command and checkout are unchanged. " if prior_tree else "The previous timeout has no source snapshot; the current checkout is recorded for comparison. ")
                        + "Diagnose the hang and change the implementation or validation command before retrying."
                    )
                    exit_code, classification = 125, "REPEAT_PREVENTED"
                else:
                    if not command.strip():
                        raise ValueError("empty validation command")
                    try:
                        arguments = shlex.split(command)
                    except ValueError:
                        # Bash parses the program; shlex is only a hint for requested Xcode suites.
                        arguments = []
                    capture_directory = artifact.with_suffix(".xcode")
                    effective_command, capture_environment = prepare_capture(command, capture_directory)
                    report_variables = report_environment(artifact)
                    timed_out = False
                    if PROJECT_REPORT_PATH.as_posix() in command:
                        project_report_start = time_ns()
                    with artifact.open("wb") as log:
                        process = await asyncio.create_subprocess_exec(
                            "/bin/bash", "-o", "pipefail", "-c", effective_command, cwd=worktree.path, stdout=log,
                            env={**os.environ, **capture_environment, **report_variables},
                            stderr=asyncio.subprocess.STDOUT, start_new_session=True,
                        )
                        try:
                            await asyncio.wait_for(process.wait(), VALIDATION_TIMEOUT_SECONDS)
                        except TimeoutError:
                            timed_out = True
                        finally:
                            if timed_out or process.returncode is None:
                                cleanup = asyncio.create_task(_terminate_validation(process))
                                try:
                                    cleanup_warnings = await asyncio.shield(cleanup)
                                except asyncio.CancelledError:
                                    cleanup_warnings = await cleanup
                                    raise
                                finally:
                                    cleanup_failed = process.returncode is None
                    if project_report_start is not None:
                        project_report_end = time_ns()
                    output = artifact.read_text(errors="replace")
                    exit_code = 124 if timed_out else process.returncode or 0
                    if timed_out:
                        output += f"\nCARLO: validation command timed out after {VALIDATION_TIMEOUT_SECONDS:g}s\n"
                    if not timed_out:
                        report_directory = Path(report_variables["CARLO_TEST_REPORT_DIR"])
                        test_results = await read_results(capture_directory, report_directory)
                        test_summary, tests_rejected = result_summary(test_results)
                        if test_summary:
                            output += "\n" + test_summary + "\n"
                        if exit_code == 0 and tests_rejected:
                            exit_code = 1
                        try:
                            await export_xcode_attachments(
                                test_results, capture_directory, report_directory,
                            )
                        except OSError as error:
                            output += f"\nCARLO: test report could not be saved: {error}\n"
                    missing_tests = _missing_requested_xcode_tests(arguments, output) if not test_results else []
                    if exit_code == 0 and missing_tests:
                        output += "\nCARLO: requested tests did not run: " + ", ".join(missing_tests)
                        exit_code = 1
                    classification = "TIMED_OUT" if timed_out else "VERIFIED" if exit_code == 0 else "PARTIALLY_VERIFIED"
                    if test_results and all(report.get("skipped", 0) and not report.get("passed", 0)
                                            and not report.get("failed", 0) and "error" not in report
                                            for report in test_results):
                        classification = "TESTS_SKIPPED"
                    if exit_code in (126, 127):
                        classification = "UNVERIFIABLE"
            except asyncio.CancelledError:
                cancelled = True
                output = artifact.read_text(errors="replace") + "\nCARLO: validation cancelled\n"
                exit_code = -15
                classification = "CANCELLED"
            except (FileNotFoundError, ValueError) as error:
                output = str(error)
                exit_code = 127
                classification = "UNVERIFIABLE"
            if project_report_start is not None and not cleanup_failed:
                try:
                    await asyncio.to_thread(
                        snapshot_project_report, worktree.path, Path(report_variables["CARLO_TEST_REPORT_DIR"]),
                        project_report_start, project_report_end or time_ns(),
                    )
                except OSError as error:
                    output += f"\nCARLO: project test report could not be saved: {error}\n"
            if cleanup_warnings:
                output += "\nCARLO: validation cleanup incomplete: " + "; ".join(cleanup_warnings) + "\n"
            if cleanup_failed:
                output += f"\nCARLO: validation process {process.pid} is still running; execution must stop.\n"
            artifact.write_text(output)
            result_tree = await workspace.tree_hash(worktree)
            summary = output[-4000:]
            summaries.append({"command": command, "exit_code": exit_code, "classification": classification,
                              "summary": summary, "artifact_path": str(artifact)})
            failure_count = 0 if exit_code == 0 else max(1, _failure_count(output))
            failures += failure_count
            completed += int(exit_code == 0)
            async with self.session_factory() as session:
                run = await session.get(ValidationRun, validation_id)
                run.exit_code, run.classification = exit_code, classification
                run.summary, run.failure_count = summary, failure_count
                if cleanup_warnings or cleanup_failed:
                    session.add(Event(task_id=task.id, type="validation.cleanup_warning", payload={
                        "attempt": attempt_number, "index": index, "pid": process.pid,
                        "process_exited": not cleanup_failed,
                        "reason": "; ".join(cleanup_warnings) or "Validation process did not exit after cleanup",
                    }))
                session.add(Event(task_id=task.id, type="validation.completed", payload={
                    **provenance,
                    "command": command, "attempt": attempt_number, "index": index,
                    "exit_code": exit_code, "classification": classification,
                    "validation_id": validation_id, "test_results": test_results,
                    "artifact_path": str(artifact), "source_tree": source_tree,
                    "command_key": command_key,
                    "result_tree": result_tree,
                }))
                await session.commit()
            if cancelled:
                raise asyncio.CancelledError
            if cleanup_failed:
                raise ValidationCleanupError(f"Validation process {process.pid} could not be stopped. "
                                             "The timeout was recorded; stop the remaining process before resuming. "
                                             + "; ".join(cleanup_warnings))
            if exit_code:
                check_ui_result(test_results)
            if cleanup_warnings:
                break
        combined = _validation_feedback(summaries)
        return ValidationBatch(
            failures == 0,
            ValidationSnapshot(failures, completed),
            fingerprint(0 if failures == 0 else 1, combined),
            combined,
            any(run["exit_code"] != 0 and run["command"] in parent_commands for run in summaries),
        )

    async def _finish_attempt(
        self,
        task_id: str,
        attempt_id: int,
        outcome: str,
        checkpoint: str | None,
        diff_hash: str | None,
        batch: ValidationBatch,
    ) -> None:
        async with self.session_factory() as session:
            task = await self._require_running(session, task_id, lock=True)
            attempt = await session.get(Attempt, attempt_id)
            if attempt is None:
                raise RuntimeError("attempt disappeared")
            attempt.outcome = outcome
            attempt.checkpoint_sha = checkpoint
            attempt.diff_hash = diff_hash
            attempt.error_fingerprint = None if batch.passed else batch.fingerprint
            attempt.progress = {
                **attempt.progress,
                "failures": batch.snapshot.failures,
                "completed_steps": batch.snapshot.completed_steps,
            }
            if checkpoint:
                task.checkpoint_sha = checkpoint
            await session.commit()

    async def _record_context_limit(
        self,
        task_id: str,
        attempt_id: int,
        attempt_number: int,
        checkpoint: str,
        error: ContextLimitError,
    ) -> None:
        async with self.session_factory() as session:
            task = await session.get(Task, task_id)
            attempt = await session.get(Attempt, attempt_id)
            if task is None or attempt is None:
                raise RuntimeError("task or attempt disappeared")
            attempt.outcome = "context_limit"
            attempt.checkpoint_sha = checkpoint
            task.checkpoint_sha = checkpoint
            session.add(
                Event(
                    task=task,
                    type="execution.context_limit",
                    payload={
                        "attempt": attempt_number,
                        "checkpoint": checkpoint,
                        "error": str(error)[:500],
                        "recovery": "new_session",
                    },
                )
            )
            await session.commit()

    async def _record_provider_result(
        self,
        task_id: str,
        attempt_id: int,
        attempt_number: int,
        result: AgentResult,
    ) -> None:
        artifact = (
            self.artifact_root
            / task_id
            / f"attempt-{attempt_number}"
            / "provider.json"
        )
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(
            json.dumps(
                {
                    "session_id": result.session_id,
                    "exit_code": result.exit_code,
                    "output": result.output,
                    "events": result.events,
                },
                default=str,
            )
        )
        async with self.session_factory() as session:
            task = await session.get(Task, task_id)
            attempt = await session.get(Attempt, attempt_id)
            if task is None or attempt is None:
                raise RuntimeError("task or attempt disappeared")
            attempt.artifact_path = str(artifact)
            session.add(
                Event(
                    task=task,
                    type="agent.completed",
                    payload={
                        "session_id": result.session_id,
                        "event_count": len(result.events),
                        "skills": list(result.used_skills),
                        "revisions": result.resource_revisions,
                        "packages": result.loaded_packages,
                    },
                )
            )
            await session.commit()

    async def _set_stage(self, task_id: str, stage: TaskStage) -> None:
        async with self.session_factory() as session:
            task = await self._require_running(session, task_id, lock=True)
            task.stage = stage
            await session.commit()

    @staticmethod
    async def _require_running(session: AsyncSession, task_id: str, *, lock: bool = False) -> Task:
        query = select(Task).where(Task.id == task_id)
        task = await session.scalar(query.with_for_update() if lock else query)
        if task is None or task.status != TaskStatus.IN_PROGRESS:
            raise TaskStopRequested()
        return task

    async def _set_checkpoint(self, task_id: str, checkpoint: str) -> None:
        async with self.session_factory() as session:
            task = await self._require_running(session, task_id, lock=True)
            task.checkpoint_sha = checkpoint
            session.add(
                Event(task=task, type="git.checkpoint_created", payload={"sha": checkpoint})
            )
            await session.commit()

    async def _record_scope_warning(self, task_id: str, payload: dict[str, Any]) -> None:
        async with self.session_factory() as session:
            task = await self._require_running(session, task_id)
            session.add_all(_scope_warning_events(task, payload))
            await session.commit()

    async def _escalate(
        self,
        task: Task,
        plan: PlanRevision,
        profile: AgentProfile,
        worktree: Checkout,
        reason: str,
        history: list[AttemptSignal],
        batch: ValidationBatch,
        *, coder_expert: AgentProfileRecord | None = None,
    ) -> str | None:
        evidence: dict[str, Any] = {
            "reason": reason,
            "goal": task.goal,
            "brief": plan.brief_markdown,
            "plan": plan.plan_markdown,
            "checkpoint": task.checkpoint_sha,
            "validation": batch.summary,
            "history": [asdict(signal) for signal in history],
            "skills": plan.metadata_json.get("skills", []),
        }
        async with self.session_factory() as session:
            escalation = Escalation(task_id=task.id, reason=reason, evidence=evidence)
            session.add(escalation)
            await session.commit()
            escalation_id = escalation.id
        instruction = (
            "Diagnose the implementation and return JSON with diagnosis, strategy and action. "
            "Use action retry for a needed plan/strategy correction and send it to Worker. "
            "Use action escalate only for a Worker loop without a solution; explain why the plan is sufficient "
            "and repeated Worker attempts are not making progress. Use blocked for missing external input.\n"
            + json.dumps(evidence)
        )
        def validate(response: str):
            output = _json_object(response, "diagnosis", "strategy")
            action = output.get("action", "retry")
            if not isinstance(action, str) or action not in {"retry", "revise", "replan", "escalate", "blocked"}:
                raise ValueError("Advisor returned an invalid action")
            if action == "escalate" and (not isinstance(output.get("diagnosis"), str) or not output["diagnosis"].strip()):
                raise ValueError("Expert escalation requires a diagnosis explaining the Worker loop")
            return output

        output = await self._advisor_response(
            task, profile, instruction, worktree, f"{task.id}-escalation-{escalation_id}",
            escalation_id, validate,
        )
        if output is None:
            return None
        strategy = str(output["strategy"])
        action = output.get("action", "retry")
        async with self.session_factory() as session:
            record = await session.get(Escalation, escalation_id)
            current = await session.get(Task, task.id)
            if record is None or current is None:
                raise RuntimeError("escalation disappeared")
            record.diagnosis = str(output["diagnosis"])
            record.strategy = strategy
            record.status = "completed"
            session.add(
                Event(task=current, type="escalation.completed", payload={"reason": reason})
            )
            if action in {"retry", "revise", "replan"}:
                current.stage = TaskStage.IMPLEMENTING
                previous_attempt = int(await session.scalar(select(func.coalesce(func.max(Attempt.number), 0)).where(Attempt.task_id == task.id)) or 0)
                session.add(Event(task=current, type="advisor.worker_selected", payload={
                    "profile": "implementation", "reason": record.diagnosis,
                    "previous_attempt": previous_attempt, "strategy": strategy,
                }))
            await session.commit()
        if action == "blocked":
            return None
        if action == "escalate":
            if coder_expert is None or not await self._select_expert(task.id, coder_expert, str(output["diagnosis"]), strategy):
                return None
        return strategy

    @staticmethod
    def _implementation_instruction(
        task: Task, plan: PlanRevision, strategy: str
    ) -> str:
        if task.parent_task_id is not None:
            return (
                f"Implement {task.id}: {task.goal}\n\n"
                f"Current strategy: {strategy}\n"
                "Work only inside this worktree. Run no undeclared deployment commands."
            )
        implementation_tasks = plan.metadata_json.get("implementation_tasks", [])
        return (
            f"Implement {task.id}: {task.goal}\n\n"
            f"Approved plan:\n{plan.plan_markdown}\n\n"
            f"Implementation tasks:\n{json.dumps(implementation_tasks)}\n\n"
            f"Current strategy: {strategy}\n"
            "Work only inside this worktree. Run no undeclared deployment commands."
        )

    @staticmethod
    def _context_recovery_instruction(task: Task, checkpoint: str) -> str:
        return (
            f"Continue only subtask {task.id}: {task.goal}\n\n"
            "The previous session reached its context limit. Its work is saved in "
            f"the current worktree at checkpoint {checkpoint}. Inspect the existing "
            "files and recent Git history, then finish this subtask from that state. "
            "Do not restart the broader plan. Run the repository's relevant tests."
        )

    @staticmethod
    def _focused_retry_instruction(task: Task, validation_feedback: str | None = None) -> str:
        checkpoint = f" at checkpoint {task.checkpoint_sha}" if task.checkpoint_sha else ""
        feedback = (
            f"\n\nThe previous validation failed. Fix these exact failures before rerunning it:\n{validation_feedback}"
            if validation_feedback else ""
        )
        return (
            f"Retry only subtask {task.id}: {task.goal}\n\n"
            f"Continue from the existing worktree{checkpoint}. Inspect the current "
            "files and recent Git history, fix the failed implementation, and run the "
            "repository's relevant tests. After a validation timeout, diagnose the hang and "
            "make a concrete intervention before rerunning that command; do not repeat it "
            "unchanged or weaken the parent's acceptance criteria. "
            "Skipped tests are unverified: inspect their skip conditions and try the real test instead of "
            "assuming the host cannot run it or removing required verification. "
            "Do not restart or request the broader plan."
            f"{feedback}"
        )


def _failure_count(output: str) -> int:
    match = re.search(r"(\d+)\s+failed", output, re.IGNORECASE)
    return int(match.group(1)) if match else 1


def _missing_requested_xcode_tests(arguments: list[str], output: str) -> list[str]:
    if not any(Path(argument).name == "xcodebuild" for argument in arguments) or "test" not in arguments:
        return []
    selectors: list[str] = []
    for index, argument in enumerate(arguments):
        if argument.startswith("-only-testing:"):
            selectors.append(argument.split(":", 1)[1])
        elif argument == "-only-testing" and index + 1 < len(arguments):
            selectors.append(arguments[index + 1])
    suite_markers = re.findall(
        r"^\s*Test Suite ['\"]([^'\"]+)['\"] (?:started|passed|failed)\b",
        output,
        re.IGNORECASE | re.MULTILINE,
    )
    case_markers = re.findall(
        r"^\s*Test Case ['\"]([^'\"]+)['\"] (?:started|passed|failed)\b",
        output,
        re.IGNORECASE | re.MULTILINE,
    )
    case_runs: set[tuple[str, str]] = set()
    for marker in case_markers:
        if marker.startswith("-[") and marker.endswith("]") and " " in marker:
            qualified, method = marker[2:-1].split(" ", 1)
            case_runs.add((qualified.rsplit(".", 1)[-1], method))
    missing: list[str] = []
    for selector in selectors:
        components = selector.split("/")[1:]
        if not components:
            continue
        suite = components[0]
        method = components[1] if len(components) > 1 else None
        ran = (
            (suite, method) in case_runs
            if method
            else any(marker == suite or marker.endswith(f".{suite}") for marker in suite_markers)
            or any(case_suite == suite for case_suite, _ in case_runs)
        )
        if not ran:
            missing.append(selector)
    return missing


def major_deviation(output: str) -> dict[str, str] | None:
    try:
        value = json.loads(output).get("major_deviation")
    except (AttributeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict):
        return None
    summary, reason = value.get("summary"), value.get("reason")
    if not isinstance(summary, str) or not isinstance(reason, str):
        return None
    return {"summary": summary, "reason": reason}
