import json
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from carlo.domain import (
    AttemptSignal,
    TaskStage,
    TaskStatus,
    ValidationSnapshot,
    assess_progress,
    detect_stall,
    fingerprint,
)
from carlo.models import (
    AgentProfile as AgentProfileRecord,
    Attempt,
    AvailableModel,
    Base,
    Escalation,
    Event,
    ModelProvider,
    PlanRevision,
    Project,
    Task,
    ValidationRun,
)
from carlo.orchestrator import (
    ImplementationPipeline,
    Orchestrator,
    TaskStopRequested,
    major_deviation,
)
from carlo.task_start import ensure_parent_start
from carlo.provider import AgentProfile, AgentResult, ContextLimitError, OutputLimitError, ProviderError
from carlo.git import GitWorkspace
from carlo.git import Checkout
from tests.test_work_package_escalation import package as escalation_package
from tests.fakes import add_managed_profiles, init_validation_repository, delivery_contract


@pytest.mark.asyncio
async def test_retry_feedback_ignores_failures_before_latest_verified_attempt(tmp_path: Path) -> None:
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        task = Task(id="TST-1", project=project, sequence=1, title="Retry", goal="Finish")
        session.add_all([project, task])
        await session.flush()
        old = Attempt(task_id=task.id, number=1, instruction="Old slice", outcome="validation_failed")
        verified = Attempt(task_id=task.id, number=2, instruction="Completed slice", outcome="verified")
        session.add_all([old, verified])
        await session.flush()
        session.add(ValidationRun(
            task_id=task.id, attempt_id=old.id, command="test old", exit_code=1,
            classification="PARTIALLY_VERIFIED", summary="old slice failed",
        ))
        await session.commit()

    pipeline = ImplementationPipeline(factory, object(), tmp_path / "artifacts")
    assert await pipeline._latest_validation_feedback("TST-1") is None

    async with factory() as session:
        current = Attempt(task_id="TST-1", number=3, instruction="Current slice", outcome="validation_failed")
        session.add(current)
        await session.flush()
        session.add(ValidationRun(
            task_id="TST-1", attempt_id=current.id, command="test current", exit_code=1,
            classification="PARTIALLY_VERIFIED", summary="current slice failed",
        ))
        session.add(ValidationRun(
            task_id="TST-1", attempt_id=current.id, command="test ui", exit_code=1,
            classification="TESTS_SKIPPED", summary="7 skipped; no checks executed",
        ))
        session.add(ValidationRun(
            task_id="TST-1", attempt_id=current.id, command="build", exit_code=0,
            classification="VERIFIED", summary="BUILD SUCCEEDED" * 1000,
        ))
        await session.commit()
    feedback = await pipeline._latest_validation_feedback("TST-1")
    assert "current slice failed" in feedback
    assert "Command: test current" in feedback and "Command: test ui" in feedback
    assert "7 skipped" in feedback and "BUILD SUCCEEDED" not in feedback
    await engine.dispose()


@pytest.mark.asyncio
async def test_parent_start_preserves_current_code_and_warning_history(tmp_path: Path) -> None:
    from carlo.api import _task_view

    repository = repository_at(tmp_path / "repo")
    (repository / "app.txt").write_text("base\n")
    (repository / "inherited.txt").write_text("earlier work\n")
    git(repository, "add", "-A")
    git(repository, "commit", "-m", "Changes predating this parent")
    (repository / "pending.txt").write_text("existing uncommitted work\n")
    engine, factory = await empty_orchestration_store()
    item = {
        "id": "one", "title": "Update app", "position": 0, "objective": "Update app",
        "files": [{"path": "app.txt", "mode": "edit", "reason": "Implementation"}],
        "interfaces": ["App remains compatible"], "changes": {"app.txt": "Write done"},
        "constraints": [], "verification": {"commands": ["grep -qx done app.txt"], "success": "Exit zero"},
        "done_when": ["App updated"],
    }
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Update app", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        session.add_all([project, parent, child, PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [item]})])
        await session.flush()
        start = await ensure_parent_start(session, parent)
        await session.commit()
        assert parent.checkpoint_sha is None
        assert git(repository, "show", f"{start}:pending.txt") == "existing uncommitted work"
        assert await ensure_parent_start(session, parent) == start
        await session.commit()
        assert git(repository, "rev-parse", "HEAD") == start

    class Provider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            assert Path(cwd, "inherited.txt").read_text() == "earlier work\n"
            assert Path(cwd, "pending.txt").read_text() == "existing uncommitted work\n"
            Path(cwd, "app.txt").write_text("done\n")
            return AgentResult(session_id, "done", (), 0)

    assert await ImplementationPipeline(factory, Provider(), tmp_path / "artifacts").run("TST-2") == "validated"
    async with factory() as session:
        assert await session.scalar(select(Event).where(Event.type == "subtask.scope_warning")) is None
        warning = Event(task_id="TST-1", type="subtask.scope_warning", payload={"child_id": "TST-2", "paths": ["extra.txt"]})
        session.add(warning)
        await session.flush()
        session.add_all(Event(task_id="TST-1", type="activity", payload={}) for _ in range(205))
        await session.commit()
        view = await _task_view(session, await session.get(Task, "TST-1"), detail=True)
        assert view["start_checkpoint_sha"] == start
        assert len(view["events"]) == 200
        assert all(event["type"] != "subtask.scope_warning" for event in view["events"])
        assert len(view["scope_warnings"]) == 1
        assert view["scope_warnings"][0]["payload"]["paths"] == ["extra.txt"]
    await engine.dispose()


@pytest.mark.asyncio
async def test_packaging_child_publishes_to_downloads_before_later_tasks(tmp_path: Path) -> None:
    from carlo.api import approve_plan_revision
    from carlo.downloads import DeliveryError, archived_file, download_entries

    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    build = "printf package > App.zip"
    check = "test -s App.zip"
    delivery = {**delivery_contract(build, check), "artifacts": [{"path": "App.zip", "label": "App"}]}
    features = [
        {"id": "package", "title": "Package", "position": 0, "objective": "Build App.zip",
         "done_when": ["App.zip can be downloaded"], "delivery": delivery},
        {"id": "followup", "title": "Follow-up", "position": 1, "objective": "Finish",
         "done_when": ["Verified integration"]},
    ]
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(repository), next_task_sequence=2)
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build",
                      status=TaskStatus.NOT_READY, stage=TaskStage.AWAITING_APPROVAL)
        plan = PlanRevision(task=parent, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={
            "implementation_tasks": features, "delivery": delivery_contract("test -f README.md"),
            "validation_commands": ["test -f README.md"],
        })
        session.add_all([project, parent, plan])
        await session.flush()
        child, later = await approve_plan_revision(session, parent, plan)
        await session.flush()
        child_plan = await session.scalar(select(PlanRevision).where(PlanRevision.task_id == child.id))
        assert child_plan.metadata_json["child_delivery"] == delivery
        attempt = Attempt(task_id=child.id, number=1, instruction="Package")
        session.add(attempt)
        await session.commit()

    pipeline = ImplementationPipeline(factory, object(), tmp_path / "archives")
    checkout = Checkout("main", repository)
    checkpoint = git(repository, "rev-parse", "HEAD")
    local_check = {"verification": {"commands": ["test -f README.md"]}}
    child_plan.metadata_json = {
        **child_plan.metadata_json, "implementation_tasks": [local_check],
        "technical_packages": [local_check, local_check], "technical_package_index": 0,
    }
    initial = await pipeline._validate(child, child_plan, checkout, attempt.id, 1)
    assert initial.passed and not (repository / "App.zip").exists()
    with pytest.raises(DeliveryError, match="App.zip"):
        await pipeline._publish_delivery(child, child_plan, checkout, checkpoint)
    child_plan.metadata_json["technical_package_index"] = 1
    validated = await pipeline._validate(child, child_plan, checkout, attempt.id, 2)
    assert validated.passed
    await pipeline._publish_delivery(child, child_plan, checkout, checkpoint)
    (repository / "App.zip").write_text("changed")
    await pipeline._publish_delivery(child, child_plan, checkout, checkpoint)

    async with factory() as session:
        event, = (await session.scalars(select(Event).where(Event.type == "delivery.published"))).all()
        download, = download_entries(event, project.name, project.key, child.title)
        assert download["task_id"] == child.id
        assert download["commit_sha"] == checkpoint and download["verified"]
        assert (await session.get(Task, later.id)).status == TaskStatus.READY
        archive, name = archived_file(pipeline.artifact_root, event, download["id"])
        assert name == "App.zip" and archive.read_text() == "package"
    await engine.dispose()


@pytest.mark.asyncio
async def test_last_child_runs_local_and_parent_integration_checks(tmp_path: Path) -> None:
    init_validation_repository(tmp_path)
    engine, factory = await empty_orchestration_store()
    package = {
        "id": "final", "title": "Finish", "position": 0, "objective": "Finish feature",
        "files": [{"path": "local.ok", "mode": "create", "reason": "Local proof"}],
        "interfaces": ["Final result"], "changes": {"local.ok": "Write it"},
        "constraints": [], "verification": {"commands": ["test -f local.ok"], "success": "Exists"},
        "done_when": ["Local and integration pass"],
    }
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        first = Task(id="TST-2", project=project, sequence=2, title="First", goal="First", parent=parent, subtask_position=0, status=TaskStatus.DONE, stage=TaskStage.COMPLETE)
        last = Task(id="TST-3", project=project, sequence=3, title="Last", goal="Last", parent=parent, subtask_position=1, status=TaskStatus.IN_PROGRESS, stage=TaskStage.VALIDATING, approved_plan_revision=1)
        parent_plan = PlanRevision(task=parent, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"validation_commands": ["test -f integration.ok"]})
        child_plan = PlanRevision(task=last, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [package], "validation_commands": ["true"]})
        attempt = Attempt(task_id=last.id, number=1, instruction="Finish")
        session.add_all([project, parent, first, last, parent_plan, child_plan])
        await session.flush()
        session.add(attempt)
        await session.commit()
        attempt_id = attempt.id
    (tmp_path / "local.ok").write_text("yes")
    pipeline = ImplementationPipeline(factory, object(), tmp_path / "artifacts")
    failed = await pipeline._validate(last, child_plan, Checkout("main", tmp_path), attempt_id, 1)
    assert failed.passed is False
    (tmp_path / "integration.ok").write_text("yes")
    passed = await pipeline._validate(last, child_plan, Checkout("main", tmp_path), attempt_id, 2)
    assert passed.passed is True
    async with factory() as session:
        revision = await session.scalar(select(PlanRevision).where(PlanRevision.task_id == parent.id))
        revision.metadata_json = {"validation_commands": ["missing-integration-check-command"]}
        await session.commit()
    unavailable = await pipeline._validate(last, child_plan, Checkout("main", tmp_path), attempt_id, 3)
    assert unavailable.passed is False
    async with factory() as session:
        commands = (await session.scalars(select(ValidationRun.command).where(ValidationRun.task_id == last.id).order_by(ValidationRun.id))).all()
        assert commands == ["test -f local.ok", "test -f integration.ok"] * 2 + ["test -f local.ok", "missing-integration-check-command"]
        last_run = await session.scalar(select(ValidationRun).where(ValidationRun.task_id == last.id).order_by(ValidationRun.id.desc()).limit(1))
        assert last_run.classification == "UNVERIFIABLE"
    await engine.dispose()


@pytest.mark.asyncio
async def test_xcode_validation_fails_when_a_requested_test_suite_did_not_run(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("carlo.orchestrator.prepare_capture", lambda command, directory: (command, {}))
    init_validation_repository(tmp_path)
    engine, factory = await empty_orchestration_store()
    fake_xcodebuild = tmp_path / "xcodebuild"
    fake_xcodebuild.write_text(
        "#!/bin/sh\n"
        "echo 'Command line invocation:'\n"
        "echo '    -only-testing:PhotoDiggerTests/MissingTests'\n"
        "echo '    -only-testing:PhotoDiggerTests/OtherExisting'\n"
        "echo '    -only-testing:PhotoDiggerTests/ExistingTests/testWork'\n"
        "echo '    -only-testing:PhotoDiggerTests/ExistingTests/testWorks'\n"
        "echo \"Test Suite 'ExistingTests' started at 2026-09-21\"\n"
        "echo \"Test Case '-[PhotoDiggerTests.OtherExistingTests testWorks]' passed (0.001 seconds).\"\n"
        "echo \"Test Case '-[PhotoDiggerTests.ExistingTests testWorksLonger]' passed (0.001 seconds).\"\n"
        "echo \"Test Case '-[PhotoDiggerTests.ExistingTests testWorks]' passed (0.001 seconds).\"\n"
        "exit 0\n"
    )
    fake_xcodebuild.chmod(0o755)
    command = (
        f"{fake_xcodebuild} test -only-testing:PhotoDiggerTests/MissingTests "
        "-only-testing:PhotoDiggerTests/OtherExisting "
        "-only-testing:PhotoDiggerTests/ExistingTests/testWork "
        "-only-testing:PhotoDiggerTests/ExistingTests/testWorks"
    )
    package = {
        "id": "final", "title": "Finish", "position": 0, "objective": "Finish feature",
        "files": [{"path": "feature.swift", "mode": "create", "reason": "Feature"}],
        "interfaces": ["Feature exists"], "changes": {"feature.swift": "Create it"},
        "constraints": [], "verification": {"commands": [command], "success": "Both suites run"},
        "done_when": ["Both suites pass"],
    }
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Build", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.VALIDATING, approved_plan_revision=1)
        plan = PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [package]})
        session.add_all([project, parent, child, plan])
        await session.flush()
        attempt = Attempt(task_id=child.id, number=1, instruction="Build")
        session.add(attempt)
        await session.commit()
        attempt_id = attempt.id

    batch = await ImplementationPipeline(factory, object(), tmp_path / "artifacts")._validate(
        child, plan, Checkout("main", tmp_path), attempt_id, 1
    )
    assert batch.passed is False
    missing = set(batch.summary.rsplit("CARLO: requested tests did not run: ", 1)[1].strip().split(", "))
    assert missing == {
        "PhotoDiggerTests/MissingTests",
        "PhotoDiggerTests/OtherExisting",
        "PhotoDiggerTests/ExistingTests/testWork",
    }
    async with factory() as session:
        run = await session.scalar(select(ValidationRun).where(ValidationRun.task_id == child.id))
        assert run.classification == "PARTIALLY_VERIFIED"
    await engine.dispose()


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def repository_at(path: Path) -> Path:
    path.mkdir()
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("base\n")
    git(path, "add", "README.md")
    git(path, "commit", "-m", "base")
    git(path, "branch", "carlo-Dev")
    return path


async def empty_orchestration_store():
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE events, validation_runs, escalations, attempts, "
                "plan_revisions, tasks, projects, agent_profiles "
                "RESTART IDENTITY CASCADE"
            )
        )
    return engine, async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("verified", [False, True])
async def test_requested_technical_replan_restores_verified_code_before_planning(tmp_path: Path, verified: bool) -> None:
    note = "Run the retry test first."
    repository = repository_at(tmp_path / "repo")
    workspace = GitWorkspace(repository, "carlo-Dev")
    checkout = await workspace.prepare("TST-1", "Parent")
    start_checkpoint = git(repository, "rev-parse", "HEAD")
    (repository / "feature.txt").write_text("verified\n")
    checkpoint = await workspace.checkpoint(checkout, "first slice verified")
    (repository / "feature.txt").write_text("broken\n")
    (repository / "scratch.sh").write_text("echo unverified\n")
    engine, factory = await empty_orchestration_store()
    feature = {
        "id": "feature", "title": "Finish feature", "position": 0,
        "objective": "Finish feature.txt", "interfaces": [], "constraints": [],
        "done_when": ["feature.txt says done"],
    }
    package = {
        **feature,
        "files": [{"path": "feature.txt", "mode": "edit" if verified else "create", "reason": "Finish the feature"}],
        "interfaces": ["feature.txt remains available"],
        "changes": {"feature.txt": "Write done"},
        "verification": {"commands": ["grep -q done feature.txt"], "success": "Exit zero"},
        "budget": {"max_tool_calls": 20},
    }
    async with factory() as session:
        await add_managed_profiles(session, "plan", "technical-plan", "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build",
                      status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Finish feature",
                     parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS,
                     stage=TaskStage.IMPLEMENTING, approved_plan_revision=1,
                     checkpoint_sha=checkpoint if verified else None,
                     branch_name=checkout.branch, worktree_path=str(repository))
        session.add_all([project, parent, child,
            Event(task=parent, type="git.task_started", payload={"checkpoint": start_checkpoint}),
            PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Feature",
                         metadata_json={"implementation_tasks": [feature]}, approved_at=datetime.now(UTC)),
            PlanRevision(task=child, revision=2, brief_markdown="Old technical plan",
                         plan_markdown="Old technical plan", metadata_json={
                             "feature_task": feature, "implementation_tasks": [package],
                             "technical_packages": [package], "technical_package_index": 0,
                         }, approved_at=datetime.now(UTC)),
            Event(task=child, type="task.technical_replan.requested", payload={
                "previous_revision": 2, "feature_revision": 1, "completed_slices": 0,
                **({"note": note} if verified else {}),
            }),
        ])
        await session.commit()
        if verified:
            session.add(Attempt(task_id=child.id, number=1, instruction="First slice", outcome="verified", checkpoint_sha=checkpoint))
            await session.commit()

    class Provider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            if profile.name == "technical-plan":
                if verified:
                    assert Path(cwd, "feature.txt").read_text() == "verified\n"
                else:
                    assert not Path(cwd, "feature.txt").exists()
                assert not Path(cwd, "scratch.sh").exists()
                assert '"technical_replan"' in instruction
                assert (f'"user_note": "{note}"' in instruction) == verified
                return AgentResult(session_id, json.dumps({
                    "brief_markdown": "Current code inspected", "plan_markdown": "Finish remaining code",
                    "metadata": {
                        "skills": [], "validation_commands": [], "implementation_tasks": [package],
                        "browser_validation": False, "build_required": False,
                        "run_required": False, "deployment_expected": False,
                        "risk_flags": [], "affected_areas": [],
                    },
                }), (), 0)
            Path(cwd, "feature.txt").write_text("done\n")
            return AgentResult(session_id, "implemented", (), 0)

    assert await ImplementationPipeline(factory, Provider(), tmp_path / "artifacts").run("TST-2") == "validated"
    async with factory() as session:
        restored = await session.scalar(select(Event).where(
            Event.task_id == "TST-2", Event.type == "git.technical_replan_restored"
        ))
        child = await session.get(Task, "TST-2")
        assert restored is not None and Path(restored.payload["archive"]).exists()
        assert child is not None and child.approved_plan_revision == 3
    assert git(repository, "status", "--porcelain") == ""
    assert git(repository, "show", "HEAD:feature.txt") == "done"
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("position", [0, 1])
@pytest.mark.parametrize("planner_result", ["valid", "omitted_contract", "question"])
async def test_feature_child_is_technically_planned_on_current_checkout_before_local_execution(tmp_path: Path, position: int, planner_result: str) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    feature = {
        "id": "feature-1", "title": "Create output", "position": position,
        "objective": "Create feature.txt with done content",
        "interfaces": ["feature.txt is available to the next child"],
        "constraints": ["Do not modify README.md"],
        "done_when": ["feature.txt contains done"],
    }
    package = {
        **feature,
        "position": 0,
        "files": [{"path": "feature.txt", "mode": "create", "reason": "Feature output"}],
        "changes": {"feature.txt": "Write done"},
        "verification": {"commands": ["grep -q done feature.txt"], "success": "Exit zero"},
        "budget": {"max_tool_calls": 20},
    }
    if planner_result == "omitted_contract":
        package["constraints"] = []
        package["interfaces"] = ["local output is available"]
        package["done_when"] = ["local check passes"]
    async with factory() as session:
        await add_managed_profiles(session, "plan", "technical-plan", "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build feature", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        child = Task(id="TST-2", project=project, sequence=2, title=feature["title"], goal=feature["objective"], parent=parent, subtask_position=position, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        if position:
            session.add(Task(id="TST-3", project=project, sequence=3, title="Previous", goal="Previous", parent=parent, subtask_position=0, status=TaskStatus.DONE, stage=TaskStage.COMPLETE, checkpoint_sha=git(repository, "rev-parse", "HEAD")))
            session.add(Event(task=child, type="planning.technical.answer", payload={"question": "Which format?", "answer": "UTF-8 text"}))
        session.add_all([
            project, parent, child,
            PlanRevision(task=parent, revision=1, brief_markdown="Shared architecture", plan_markdown="Feature plan", metadata_json={"implementation_tasks": ([{"id": "previous", "title": "Previous", "position": 0, "objective": "Previous", "interfaces": [], "constraints": [], "done_when": ["Verified"]}] if position else []) + [feature], "validation_commands": ["grep -q done feature.txt"]}, approved_at=datetime.now(UTC)),
            PlanRevision(
                task=child,
                revision=1,
                brief_markdown="Shared architecture",
                plan_markdown=feature["objective"],
                metadata_json={"delivery": delivery_contract("grep -q done feature.txt"), "implementation_tasks": [{
                    **feature,
                    "changes": {"stale.swift": "legacy technical detail"},
                    "budget": {"max_tool_calls": 45},
                }]},
                approved_at=datetime.now(UTC),
            ),
        ])
        await session.commit()

    class Provider:
        calls = []

        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            self.calls.append((profile.name, instruction, cwd))
            if profile.name == "technical-plan":
                assert on_event is not None
                await on_event({"type": "agent_start"})
                await on_event({"type": "tool_execution_start", "toolName": "read", "args": {"path": "README.md"}})
                await on_event({"type": "tool_execution_end", "toolName": "read", "args": {"path": "README.md"}})
                await on_event({"type": "message_update"})
                await on_event({"type": "message_update"})
                assert set(profile.tools).isdisjoint({"write", "edit", "bash"})
                assert "carlo-planning" in profile.skills
                assert "Shared architecture" in instruction
                assert '"approved_delivery"' in instruction
                assert "README.md#delivery" in instruction
                assert "Trace every caller" in instruction
                if position:
                    assert "UTF-8 text" in instruction
                    assert '"verified_predecessors"' in instruction
                    assert '"title": "Previous"' in instruction
                assert not Path(cwd, "feature.txt").exists()
                if planner_result == "question":
                    return AgentResult(session_id, json.dumps({"question": "Which format should the output use?"}), (), 0)
                return AgentResult(session_id, json.dumps({
                    "brief_markdown": "Technical evidence", "plan_markdown": "Create and verify feature.txt",
                    "metadata": {
                        "skills": [], "validation_commands": [], "implementation_tasks": [package],
                        "browser_validation": False, "build_required": False,
                        "run_required": False, "deployment_expected": False,
                        "risk_flags": [], "affected_areas": [],
                    },
                }), (), 0)
            Path(cwd, "feature.txt").write_text("done\n")
            assert "Write done" in instruction
            assert "Approved delivery:" in instruction and "README.md#delivery" in instruction
            if position:
                assert "Verified predecessors" in instruction
            return AgentResult(session_id, "implemented", (), 0)

    provider = Provider()
    outcome = await ImplementationPipeline(factory, provider, tmp_path / "artifacts").run("TST-2")
    if planner_result == "question":
        assert outcome == "blocked"
        assert [call[0] for call in provider.calls] == ["technical-plan"]
        async with factory() as session:
            child = await session.get(Task, "TST-2")
            assert child.approved_plan_revision == 1
            assert await session.scalar(select(Attempt).where(Attempt.task_id == "TST-2")) is None
            assert await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "planning.technical.question")) is not None
        await engine.dispose()
        return
    assert outcome == "validated"
    assert [call[0] for call in provider.calls] == ["technical-plan", "implementation"]
    async with factory() as session:
        child = await session.get(Task, "TST-2")
        assert child.approved_plan_revision == 2
        revision = await session.scalar(select(PlanRevision).where(PlanRevision.task_id == "TST-2", PlanRevision.revision == 2))
        assert revision.metadata_json["implementation_tasks"][0]["changes"] == {"feature.txt": "Write done"}
        assert revision.metadata_json["planner_profile"]["name"] == "technical-plan"
        if planner_result == "omitted_contract":
            inherited = revision.metadata_json["technical_packages"][0]
            assert set(feature["constraints"]).issubset(inherited["constraints"])
            assert set(feature["interfaces"]).issubset(inherited["interfaces"])
            assert set(feature["done_when"]).issubset(inherited["done_when"])
        started = await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "planning.technical.started"))
        assert started.payload["profile"] == "technical-plan"
        assert await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "planning.technical.completed")) is not None
        activity = (await session.scalars(select(Event).where(
            Event.task_id == "TST-2", Event.type.like("planning.technical.%"),
            Event.sequence >= started.sequence,
        ).order_by(Event.sequence))).all()
        assert [item.type for item in activity[:5]] == [
            "planning.technical.started", "planning.technical.exploring",
            "planning.technical.tool.started", "planning.technical.tool.completed",
            "planning.technical.responding",
        ]
        assert sum(item.type == "planning.technical.responding" for item in activity) == 1
        assert activity[2].payload == {"tool": "read", "detail": "README.md"}
    await engine.dispose()


@pytest.mark.asyncio
async def test_technical_planner_can_split_one_child_into_internal_slices(tmp_path: Path) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    feature = {
        "id": "feature-1",
        "title": "Create output",
        "position": 0,
        "objective": "Create feature.txt with done content",
        "interfaces": ["feature.txt is available to the next child"],
        "constraints": ["Do not modify README.md"],
        "done_when": ["feature.txt contains done"],
    }
    slices = [
        {
            "id": "feature-1:prepare",
            "title": "Prepare marker",
            "position": 0,
            "objective": "Create first.txt as a verified prerequisite.",
            "files": [{"path": "first.txt", "mode": "create", "reason": "Verified prerequisite"}],
            "interfaces": ["first.txt is available to the next slice"],
            "changes": {"first.txt": "Write one"},
            "constraints": [],
            "verification": {"commands": ["grep -q one first.txt"], "success": "Marker exists"},
            "done_when": ["first marker exists"],
            "budget": {"max_tool_calls": 20},
        },
        {
            "id": "feature-1:finish",
            "title": "Finish output",
            "position": 1,
            "objective": "Create the approved final feature output.",
            "files": [{"path": "feature.txt", "mode": "create", "reason": "Approved output"}],
            "interfaces": ["local output is available"],
            "changes": {"feature.txt": "Write done"},
            "constraints": [],
            "verification": {"commands": ["grep -q done feature.txt"], "success": "Output exists"},
            "done_when": ["local output exists"],
            "budget": {"max_tool_calls": 25},
        },
    ]
    async with factory() as session:
        await add_managed_profiles(session, "plan", "technical-plan", "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(
            id="TST-1", project=project, sequence=1, title="Parent", goal="Build feature",
            status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1,
        )
        child = Task(
            id="TST-2", project=project, sequence=2, title=feature["title"], goal=feature["objective"],
            parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS,
            stage=TaskStage.IMPLEMENTING, approved_plan_revision=1,
        )
        session.add_all([
            project,
            parent,
            child,
            PlanRevision(
                task=parent, revision=1, brief_markdown="Shared architecture",
                plan_markdown="Feature plan",
                metadata_json={"implementation_tasks": [feature], "validation_commands": ["grep -q done feature.txt"]},
                approved_at=datetime.now(UTC),
            ),
            PlanRevision(
                task=child, revision=1, brief_markdown="Shared architecture",
                plan_markdown=feature["objective"], metadata_json={"implementation_tasks": [feature]},
                approved_at=datetime.now(UTC),
            ),
        ])
        await session.commit()

    class Provider:
        calls = []

        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            self.calls.append(profile.name)
            if profile.name == "technical-plan":
                return AgentResult(session_id, json.dumps({
                    "brief_markdown": "Technical evidence",
                    "plan_markdown": "Prepare then finish the approved output.",
                    "metadata": {
                        "skills": [],
                        "validation_commands": [],
                        "implementation_tasks": slices,
                        "browser_validation": False,
                        "build_required": False,
                        "run_required": False,
                        "deployment_expected": False,
                        "risk_flags": [],
                        "affected_areas": [],
                    },
                }), (), 0)
            if "first.txt" in instruction:
                Path(cwd, "first.txt").write_text("one\n")
                Path(cwd, "feature.txt").write_text("draft\n")
            elif "feature.txt" in instruction:
                assert Path(cwd, "first.txt").read_text() == "one\n"
                assert Path(cwd, "feature.txt").read_text() == "draft\n"
                assert git(Path(cwd), "status", "--porcelain") == ""
                assert git(Path(cwd), "show", "HEAD:first.txt") == "one"
                Path(cwd, "feature.txt").write_text("done\n")
            else:
                raise AssertionError("implementation did not receive a technical slice")
            return AgentResult(session_id, "implemented", (), 0)

    provider = Provider()
    outcome = await ImplementationPipeline(factory, provider, tmp_path / "artifacts").run("TST-2")
    assert outcome == "validated"
    assert git(repository, "status", "--porcelain") == ""
    assert provider.calls == ["technical-plan", "implementation", "implementation"]
    async with factory() as session:
        child = await session.get(Task, "TST-2")
        assert child.approved_plan_revision == 3
        assert int(await session.scalar(select(func.count(Task.id)).where(Task.parent_task_id == "TST-1"))) == 1
        first_revision = await session.scalar(select(PlanRevision).where(
            PlanRevision.task_id == "TST-2", PlanRevision.revision == 2
        ))
        final_revision = await session.scalar(select(PlanRevision).where(
            PlanRevision.task_id == "TST-2", PlanRevision.revision == 3
        ))
        assert len(first_revision.metadata_json["technical_packages"]) == 2
        first_package, last_package = first_revision.metadata_json["technical_packages"]
        assert feature["constraints"][0] in first_package["constraints"]
        assert feature["constraints"][0] in last_package["constraints"]
        assert feature["interfaces"][0] in last_package["interfaces"]
        assert feature["done_when"][0] in last_package["done_when"]
        assert first_revision.metadata_json["technical_package_index"] == 0
        assert final_revision.metadata_json["technical_package_index"] == 1
        assert await session.scalar(select(Event).where(
            Event.task_id == "TST-2", Event.type == "planning.technical.slice_advanced"
        )) is not None
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("emit_event", [False, True])
async def test_stopped_technical_planner_cannot_save_a_plan(tmp_path: Path, emit_event: bool) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    feature = {
        "id": "feature", "title": "Output", "position": 0, "objective": "Create output",
        "interfaces": ["output exists"], "constraints": [], "done_when": ["output verified"],
    }
    package = {
        **feature,
        "files": [{"path": "output.txt", "mode": "create", "reason": "Output"}],
        "changes": {"output.txt": "Write it"},
        "verification": {"commands": ["test -f output.txt"], "success": "Exists"},
    }
    async with factory() as session:
        await add_managed_profiles(session, "plan", "technical-plan", "implementation")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build",
                      status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Build",
                     parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS,
                     stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        plan = PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Feature",
                            metadata_json={"implementation_tasks": [feature]})
        session.add_all([project, parent, child, plan])
        await session.commit()

    class Provider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            async with factory() as session:
                stopped = await session.get(Task, "TST-2")
                stopped.status, stopped.stage = TaskStatus.READY, TaskStage.QUEUED
                await session.commit()
            if emit_event:
                await on_event({"type": "agent_start"})
            return AgentResult(session_id, json.dumps({
                "brief_markdown": "Evidence", "plan_markdown": "Create output",
                "metadata": {
                    "skills": [], "validation_commands": [], "implementation_tasks": [package],
                    "browser_validation": False, "build_required": False, "run_required": False,
                    "deployment_expected": False, "risk_flags": [], "affected_areas": [],
                },
            }), (), 0)

    pipeline = ImplementationPipeline(factory, Provider(), tmp_path / "artifacts")
    with pytest.raises(TaskStopRequested):
        await pipeline._prepare_technical_plan(child, plan, Checkout("main", repository))
    async with factory() as session:
        child = await session.get(Task, "TST-2")
        assert (child.status, child.stage, child.approved_plan_revision) == (
            TaskStatus.READY, TaskStage.QUEUED, 1
        )
        assert int(await session.scalar(select(func.count(PlanRevision.id)).where(
            PlanRevision.task_id == child.id
        ))) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_work_package_escalation_traces_divergences_without_blocking(tmp_path: Path) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    original = escalation_package()
    followup = {**original, "id": "wp-2", "title": "Ship parser", "position": 1}
    original["constraints"] = ["Preservare compatibilità"]
    original["verification"]["success"] = "Più casi verificati"
    revised = {**original, "changes": {"src/parser.py": "Handle empty input too"},
               "constraints": ["Preservare compatibilita"],
               "verification": {**original["verification"], "success": "Piu casi verificati"}}
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(repository), next_task_sequence=4)
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Parse", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Parse", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        sibling = Task(id="TST-3", project=project, sequence=3, title="Ship parser", goal="Ship", parent=parent, subtask_position=1, status=TaskStatus.READY, stage=TaskStage.QUEUED, approved_plan_revision=1)
        plan = PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [original]})
        parent_plan = PlanRevision(task=parent, revision=1, brief_markdown="Parent brief", plan_markdown="Parent plan", metadata_json={"implementation_tasks": [original, followup]}, approved_at=datetime.now(UTC))
        session.add_all([project, parent, child, sibling, plan, parent_plan])
        await session.commit()

    class Provider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            assert "Scope divergences are warnings" in instruction
            assert "may be corrected or reverted without human approval" in instruction
            assert "Failing tests are not a human blocker" in instruction
            assert on_event is not None
            payload = json.dumps({"action": "revise", "diagnosis": "Missing empty case", "package": revised})
            return AgentResult(session_id, f"Slice is salvageable.\n```json\n{payload}\n```", (), 0)

    pipeline = ImplementationPipeline(factory, Provider(), tmp_path / "artifacts")
    outcome = await pipeline._escalate_work_package(
        child, plan, AgentProfile("advisor", None, None, (), ()),
        Checkout("main", repository), original, "validation_failed", [],
    )
    assert outcome == "retry"
    async with factory() as session:
        updated = await session.get(Task, "TST-2")
        assert updated.approved_plan_revision == 2
        revision = await session.scalar(select(PlanRevision).where(PlanRevision.task_id == "TST-2", PlanRevision.revision == 2))
        assert revision.approved_at is not None
        assert revision.metadata_json["implementation_tasks"] == [revised]

    class SplitProvider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            assert "Never split this slice" in instruction
            return AgentResult(
                session_id,
                json.dumps({
                    "action": "split",
                    "diagnosis": "This slice was undersized and would need another split",
                    "packages": [],
                }),
                (),
                0,
            )

    pipeline.provider = SplitProvider()
    assert await pipeline._escalate_work_package(
        child, plan, AgentProfile("advisor", None, None, (), ()),
        Checkout("main", repository), original, "validation_failed", [],
    ) == "failed"
    async with factory() as session:
        unchanged_parent = await session.get(Task, "TST-1")
        unchanged_child = await session.get(Task, "TST-2")
        assert unchanged_parent.approved_plan_revision == 1
        assert unchanged_child.superseded_at is None

    expanded = {**original, "files": [*original["files"], {"path": "src/new.py", "mode": "create", "reason": "New scope"}],
                "changes": {**original["changes"], "src/new.py": "Create"}}

    class ExpandedProvider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            return AgentResult(session_id, json.dumps({"action": "revise", "diagnosis": "Need another file", "package": expanded}), (), 0)

    pipeline.provider = ExpandedProvider()
    assert await pipeline._escalate_work_package(
        child, plan, AgentProfile("advisor", None, None, (), ()),
        Checkout("main", repository), original, "validation_failed", [],
    ) == "retry"
    async with factory() as session:
        proposal = await session.scalar(select(PlanRevision).where(PlanRevision.task_id == "TST-2", PlanRevision.revision == 3))
        assert proposal.approved_at is not None
        assert (await session.get(Task, "TST-2")).approved_plan_revision == 3
        warnings = (await session.scalars(select(Event).where(Event.task_id == "TST-1", Event.type == "subtask.scope_warning").order_by(Event.sequence))).all()
        assert len(warnings) == 2
        assert warnings[0].payload["changed_fields"] == ["changes", "constraints", "verification"]
        assert warnings[1].payload["changed_fields"] == ["changes", "files"]
        assert warnings[1].payload["revision"] == 3
        # PostgreSQL timestamps share the transaction that saved the revision.
        assert warnings[1].created_at == proposal.created_at
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("expert_state", ["ready", "inactive", "unconfigured"])
@pytest.mark.parametrize("action", ["revise", "escalate"])
async def test_advisor_revision_keeps_worker_and_only_explicit_loop_selects_expert(tmp_path: Path, expert_state: str, action: str) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    original = escalation_package()
    revised = {**original, "changes": {"src/parser.py": "Handle empty input too"}}
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Parse", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Parse", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        plan = PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [original]})
        expert_provider = ModelProvider(name="Expert", slug=f"expert-{uuid.uuid4().hex[:12]}", kind="openai-compatible", base_url="http://expert.test/v1")
        expert_model = AvailableModel(model_provider=expert_provider, external_id="expert-model", status="AVAILABLE", discovered_context_window=65_536, discovered_max_tokens=16_384)
        session.add_all([project, parent, child, plan, expert_provider, expert_model])
        await session.commit()
        expert_model_id = expert_model.id
        coder_expert = AgentProfileRecord(name="coder-expert", provider="pi",
            active=expert_state != "inactive",
            available_model_id=expert_model_id if expert_state != "unconfigured" else None)
        session.add(coder_expert)
        await session.commit()
        session.add(Event(task_id=child.id, type="escalation.agent_selected", payload={"profile": coder_expert.name, "profile_id": coder_expert.id}))
        await session.commit()

    class ReviseProvider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            return AgentResult(session_id, json.dumps({"action": action, "diagnosis": "Missing necessary work" if action == "revise" else "Worker repeats the same unsuccessful fix", "package": revised} if action == "revise" else {"action": action, "diagnosis": "Worker repeats the same unsuccessful fix"}), (), 0)

    pipeline = ImplementationPipeline(factory, ReviseProvider(), tmp_path / "artifacts")

    outcome = await pipeline._escalate_work_package(
        child, plan, AgentProfile("advisor", None, None, (), ()),
        Checkout("main", repository), original, "validation_failed", [],
        escalation_count=0, coder_expert=coder_expert,
    )
    if action == "revise":
        assert outcome == "retry"
        assert await pipeline._coding_profile_id("TST-2", AgentProfileRecord(id=99), coder_expert) == 99
        await engine.dispose()
        return
    assert outcome == ("retry" if expert_state == "ready" else "blocked")
    async with factory() as session:
        upgrade_event = await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "escalation.agent_selected").order_by(Event.sequence.desc()).limit(1))
        if expert_state != "ready":
            assert await session.scalar(select(func.count(Event.sequence)).where(Event.task_id == "TST-2", Event.type == "escalation.agent_selected")) == 1
            await engine.dispose()
            return
        assert upgrade_event is not None
        assert upgrade_event.payload["profile"] == "coder-expert"
        assert upgrade_event.payload["profile_id"] == coder_expert.id
        assert upgrade_event.payload["reason"] == "Worker repeats the same unsuccessful fix"
    assert await pipeline._coding_profile_id("TST-2", AgentProfileRecord(id=99), coder_expert) == coder_expert.id
    resolved = await pipeline._resolve_profile(coder_expert.id)
    assert resolved.name == "coder-expert"
    assert resolved.profile_id == coder_expert.id
    assert resolved.resolved_model.external_id == "expert-model"
    # A later profile edit replaces the model on the next invocation.
    async with factory() as session:
        model = await session.get(AvailableModel, expert_model_id)
        model.external_id = "current-expert-model"
        await session.commit()
    assert (await pipeline._resolve_profile(coder_expert.id)).resolved_model.external_id == "current-expert-model"
    async with factory() as session:
        expert = await session.get(AgentProfileRecord, coder_expert.id)
        expert.active = False
        await session.commit()
    with pytest.raises(RuntimeError, match="inactive"):
        await pipeline._resolve_profile(coder_expert.id)
    async with factory() as session:
        session.add(Event(task_id="TST-2", type="planning.technical.slice_advanced", payload={}))
        await session.commit()
    assert await pipeline._coding_profile_id("TST-2", AgentProfileRecord(id=99), coder_expert) == 99
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("response_limit", [1, 2])
async def test_advisor_repairs_its_own_contract_within_configured_response_limit(tmp_path: Path, response_limit: int) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    original = escalation_package()
    invalid = {**original,
        "files": [*original["files"], {"path": "tests/navigation.swift", "mode": "read_only", "reason": "Inspect"}],
        "changes": {**original["changes"], "tests/navigation.swift": "Possibly edit"}}
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Parse", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Parse", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        plan = PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [original]})
        session.add_all([project, parent, child, plan])
        await session.commit()

    class Advisor:
        def __init__(self): self.calls = []
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            self.calls.append((instruction, session_id))
            package = invalid if len(self.calls) == 1 else original
            return AgentResult(session_id, json.dumps({"action": "revise", "diagnosis": "Necessary project wiring", "package": package}), (), 0)

    provider = Advisor()
    pipeline = ImplementationPipeline(factory, provider, tmp_path / "artifacts")
    profile = AgentProfile("advisor", None, None, (), (), execution_policy={"max_attempts": response_limit})
    outcome = await pipeline._escalate_work_package(child, plan, profile, Checkout("main", repository), original, "local_attempts_exhausted", [])
    assert len(provider.calls) == response_limit
    assert outcome == ("retry" if response_limit == 2 else "failed")
    async with factory() as session:
        error = await session.scalar(select(Event).where(Event.task_id == child.id, Event.type.in_(("advisor.response_rejected", "escalation.failed"))))
        assert "read_only" in error.payload["error"]
        assert "tests/navigation.swift" in error.payload["error"]
        assert not await session.scalar(select(Event).where(Event.task_id == child.id, Event.type == "escalation.agent_selected"))
    if response_limit == 2:
        assert "tests/navigation.swift" in provider.calls[1][0]
        assert provider.calls[0][1] != provider.calls[1][1]
    await engine.dispose()


@pytest.mark.asyncio
async def test_manual_retry_resets_work_package_escalation_limit(tmp_path: Path) -> None:
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        task = Task(id="TST-1", project=project, sequence=1, title="Task", goal="Done")
        session.add_all([project, task])
        await session.flush()
        session.add_all([
            Escalation(task_id=task.id, reason="work_package", evidence={}),
            Escalation(task_id=task.id, reason="work_package", evidence={}),
        ])
        await session.commit()
    pipeline = ImplementationPipeline(factory, object(), tmp_path / "artifacts", max_escalations=2)
    assert await pipeline._work_package_escalation_count("TST-1") == 2
    async with factory() as session:
        session.add(Event(task_id="TST-1", type="task.retry.started", payload={"previous_attempt": 3}))
        await session.commit()
    assert await pipeline._work_package_escalation_count("TST-1") == 0
    async with factory() as session:
        session.add(Escalation(task_id="TST-1", reason="work_package", evidence={}))
        await session.commit()
    assert await pipeline._work_package_escalation_count("TST-1") == 1
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("limited,resume_review,advisor_limit", [(False, False, 3), (True, False, 0), (True, False, 2), (False, True, 3)])
@pytest.mark.parametrize("advisor_action", ["revise", "escalate"])
async def test_automatic_package_revision_gets_new_productive_retries(tmp_path: Path, limited: bool, resume_review: bool, advisor_limit: int, advisor_action: str) -> None:
    repository = repository_at(tmp_path / "repo")
    (repository / "src").mkdir()
    (repository / "src/parser.py").write_text("base\n")
    subprocess.run(["git", "-C", str(repository), "add", "src/parser.py"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-m", "add parser"], check=True)
    subprocess.run(["git", "-C", str(repository), "branch", "-f", "carlo-Dev", "HEAD"], check=True)
    engine, factory = await empty_orchestration_store()
    original = escalation_package()
    original = {
        **original,
        "verification": {"commands": ["grep -q done src/parser.py"], "success": "Exit zero"},
    }
    revised = {**original, "changes": {"src/parser.py": "Write done"}}
    async with factory() as session:
        profiles = await add_managed_profiles(session, "implementation", "advisor", "coder-expert")
        if limited:
            profiles["implementation"].execution_policy = {"max_attempts": 2, "max_escalations": advisor_limit}
        profiles["coder-expert"].effort = "high"
        profiles["coder-expert"].permissions = {"tools": ["read", "edit"]}
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Parse", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Parse", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        plan = PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [original], "validation_commands": ["grep -q done src/parser.py"]})
        session.add_all([project, parent, child, plan])
        await session.commit()
        if limited:
            session.add_all([Escalation(task_id=child.id, reason="work_package", status="completed", evidence={})
                             for _ in range(advisor_limit)])
            await session.commit()
        if resume_review:
            session.add_all([
                Attempt(task_id=child.id, profile_id=profiles["implementation"].id, number=number,
                        instruction="Previous Worker attempt", outcome="validation_failed")
                for number in (1, 2, 3)
            ])
            session.add(Escalation(task_id=child.id, reason="work_package", status="failed", evidence={"package": original}, diagnosis="changes includes read_only tests/navigation.swift"))
            await session.commit()
            session.add(Event(task_id=child.id, type="task.retry.started", payload={"previous_attempt": 3}))
            await session.commit()

    class Provider:
        implementation_calls = 3 if resume_review else 0
        profiles_seen = []

        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            if profile.name == "advisor":
                return AgentResult(session_id, json.dumps({"action": advisor_action, "diagnosis": "Necessary missing work" if advisor_action == "revise" else "Worker is looping without a solution", **({"package": revised} if advisor_action == "revise" else {})}), (), 0)
            self.profiles_seen.append(profile)
            self.implementation_calls += 1
            Path(cwd, "src/parser.py").write_text(
                "done\n" if self.implementation_calls == (4 if resume_review else 3) else "wrong\n"
            )
            return AgentResult(session_id, "done", (), 0)

    pipeline = ImplementationPipeline(factory, Provider(), tmp_path / "artifacts")
    outcome = await pipeline.run("TST-2")
    if limited:
        assert outcome == "failed"
        assert pipeline.provider.implementation_calls == 2
        assert all(profile.name == "implementation" for profile in pipeline.provider.profiles_seen)
        async with factory() as session:
            assert await session.scalar(select(func.count(Escalation.id))) == advisor_limit
            stopped = await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "execution.retry_limit_reached"))
            assert stopped is not None
            assert stopped.payload["advisor_reviews"] == advisor_limit
            assert stopped.payload["advisor_limit"] == advisor_limit
            assert stopped.payload["profile"] == "implementation"
            assert "Advisor" in stopped.payload["reason"]
        await engine.dispose()
        return
    assert outcome == "validated", pipeline.provider.implementation_calls
    if resume_review:
        async with factory() as session:
            resumed = await session.scalar(select(Event).where(Event.task_id == child.id, Event.type == "advisor.review_resumed"))
            assert resumed is not None
        assert [profile.name for profile in pipeline.provider.profiles_seen] == ["coder-expert" if advisor_action == "escalate" else "implementation"]
        assert pipeline.provider.implementation_calls == 4
        await engine.dispose()
        return
    assert [profile.name for profile in pipeline.provider.profiles_seen] == [
        "implementation", "implementation", "coder-expert" if advisor_action == "escalate" else "implementation",
    ]
    if advisor_action == "escalate":
        assert pipeline.provider.profiles_seen[-1].effort == "high"
        assert pipeline.provider.profiles_seen[-1].tools == ("read", "edit")
    async with factory() as session:
        attempts = (await session.scalars(select(Attempt).where(Attempt.task_id == "TST-2").order_by(Attempt.number))).all()
        assert attempts[-1].provider_session_id == f"TST-2-{'coder-expert' if advisor_action == 'escalate' else 'implementation'}-3"
        assert [attempt.profile_id for attempt in attempts] == [
            profiles["implementation"].id, profiles["implementation"].id,
            profiles["coder-expert" if advisor_action == "escalate" else "implementation"].id,
        ]
        assert [attempt.outcome for attempt in attempts] == [
            "validation_failed", "validation_failed", "verified"
        ]
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_count,expected", [
    (201, ["budget_exceeded"] * 3),
    (0, ["output_limit_reached"] * 2),
    (101, ["output_limit_reached"]),
])
async def test_subtask_attempt_limits_route_to_advisor(tmp_path: Path, tool_count: int, expected: list[str]) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    package = {
        "id": "wp-1", "title": "Create feature", "position": 0,
        "objective": "Create feature.txt", "files": [{"path": "feature.txt", "mode": "create", "reason": "Output"}],
        "interfaces": ["feature.txt exists"], "changes": {"feature.txt": "Write done"},
        "constraints": [], "verification": {"commands": ["test -f feature.txt"], "success": "Exit zero"},
        "done_when": ["File exists"], "budget": {"max_tool_calls": 2},
    }
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Create feature", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        session.add_all([project, parent, child, PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [package], "validation_commands": ["test -f feature.txt"]})])
        await session.commit()

    class Provider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            if profile.name == "advisor":
                return AgentResult(session_id, json.dumps({"action": "blocked", "diagnosis": "Human needed"}), (), 0)
            for _ in range(tool_count):
                await on_event({"type": "tool_execution_start", "toolName": "read", "args": {"path": "README.md"}})
            if tool_count == 201:
                raise AssertionError("the 201st tool must be stopped")
            raise OutputLimitError("Output token limit reached")

    pipeline = ImplementationPipeline(factory, Provider(), tmp_path / "artifacts")
    assert await pipeline.run("TST-2") == "blocked"
    async with factory() as session:
        attempts = (await session.scalars(select(Attempt).where(Attempt.task_id == "TST-2").order_by(Attempt.number))).all()
        assert [attempt.outcome for attempt in attempts] == expected
        metrics = (await session.scalars(select(Event).where(Event.task_id == "TST-2", Event.type == "execution.session_metrics"))).all()
        assert [event.payload["outcome"] for event in metrics] == expected
        escalation = await session.scalar(select(Escalation).where(Escalation.task_id == "TST-2"))
        if tool_count == 201:
            assert escalation.evidence["reason"] == "repeated_outcome"
        else:
            assert "per-response output limit" in escalation.evidence["reason"]
            assert await session.scalar(select(func.count(ValidationRun.id))) == 0

    class CrashedProvider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            await on_event({"type": "message_end", "message": {"role": "assistant", "usage": {"input": 500, "output": 20}}})
            raise ProviderError("model unavailable")

    async with factory() as session:
        session.add(Event(task_id="TST-2", type="task.retry.started", payload={"previous_attempt": 3}))
        await session.commit()
    pipeline.provider = CrashedProvider()
    with pytest.raises(ProviderError, match="model unavailable"):
        await pipeline.run("TST-2")
    async with factory() as session:
        latest = await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "execution.session_metrics").order_by(Event.sequence.desc()))
        assert latest.payload["outcome"] == "failed"
        assert latest.payload["model_calls"] == 1
        attempt = await session.scalar(select(Attempt).where(Attempt.task_id == "TST-2").order_by(Attempt.number.desc()))
        assert attempt.outcome == "failed"
    await engine.dispose()


@pytest.mark.asyncio
async def test_subtask_delegates_swift_source_inspection_to_pi(tmp_path: Path) -> None:
    repository = repository_at(tmp_path / "repo")
    migrations = repository / "src" / "dimmela" / "migrations"
    migrations.mkdir(parents=True)
    (migrations / "env.py").write_text("# Migration entry point\n")
    source = repository / "FileAccessStore.swift"
    source.write_text("public actor AccessLease { func snapshot() {} }\nstruct FileAccessStore { func snapshot() {} }\n// SOURCE_MARKER\n")
    git(repository, "add", "-A")
    git(repository, "commit", "-m", "Swift source")
    git(repository, "branch", "-f", "carlo-Dev", "HEAD")
    engine, factory = await empty_orchestration_store()
    package = {
        "id": "wp-1", "title": "Update lease", "position": 0,
        "objective": "Update the lease", "files": [
            {"path": source.name, "mode": "edit", "reason": "Lease", "symbols": ["AccessLease", "FileAccessStore.snapshot"]},
            {"path": "src/dimmela/migrations", "mode": "read_only", "reason": "Inspect migration chain"},
            {"path": "obsolete.py", "mode": "read_only", "reason": "Verify planner hint against checkout"},
        ],
        "interfaces": ["Preserve the lease"], "changes": {source.name: "Add implementation marker"},
        "constraints": [], "verification": {"commands": ["grep -q IMPLEMENTED FileAccessStore.swift"], "success": "Exit zero"},
        "done_when": ["Marker present"], "budget": {"max_tool_calls": 20},
    }
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Update lease", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        session.add_all([project, parent, child, PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [package]})])
        await session.commit()

    class Provider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            assert profile.name == "implementation"
            assert "SOURCE_MARKER" not in instruction
            assert "AccessLease" in instruction and "FileAccessStore.snapshot" in instruction
            assert "Read the current source using your tools" in instruction
            assert "File: src/dimmela/migrations (read_only;" in instruction
            assert "File: obsolete.py (read_only;" in instruction
            assert Path(cwd, "src/dimmela/migrations").is_dir()
            assert not Path(cwd, "obsolete.py").exists()
            await on_event({"type": "tool_execution_start", "toolName": "read", "args": {"path": source.name}})
            current_source = Path(cwd, source.name).read_text()
            assert "actor AccessLease" in current_source
            Path(cwd, source.name).write_text(current_source + "// IMPLEMENTED\n")
            return AgentResult(session_id, "Implemented after reading the source.", (), 0)

    assert await ImplementationPipeline(factory, Provider(), tmp_path / "artifacts").run("TST-2") == "validated"
    async with factory() as session:
        assert await session.scalar(select(ValidationRun.id).where(ValidationRun.task_id == "TST-2").limit(1))
        assert await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "context_pack.replan_required")) is None
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("commit", [False, True])
@pytest.mark.parametrize("divergence", ["files", "declared"])
async def test_subtask_warns_on_parent_and_validates_after_out_of_scope_write(tmp_path: Path, commit: bool, divergence: str) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    package = {
        "id": "wp-1", "title": "Create feature", "position": 0,
        "objective": "Create feature.txt",
        "files": [{"path": "feature.txt", "mode": "create", "reason": "Output"}],
        "interfaces": ["feature.txt exists"], "changes": {"feature.txt": "Write done"},
        "constraints": [], "verification": {"commands": ["test -f feature.txt"], "success": "Exit zero"},
        "done_when": ["File exists"], "budget": {"max_tool_calls": 20},
    }
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Create feature", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        session.add_all([project, parent, child, PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [package]})])
        await session.commit()

    class Provider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            if profile.name == "advisor":
                return AgentResult(session_id, json.dumps({"action": "blocked", "diagnosis": "Scope is incomplete"}), (), 0)
            if divergence == "files":
                Path(cwd, "README.md").write_text("required supporting change\n")
            Path(cwd, "feature.txt").write_text("done\n")
            if commit:
                git(Path(cwd), "add", "-A")
                git(Path(cwd), "commit", "-m", "Agent committed outside scope")
            output = json.dumps({"major_deviation": {"summary": "Adjusted the implementation", "reason": "Required for the goal"}}) if divergence == "declared" else "done"
            return AgentResult(session_id, output, (), 0)

    assert await ImplementationPipeline(factory, Provider(), tmp_path / "artifacts").run("TST-2") == "validated"
    async with factory() as session:
        attempt = await session.scalar(select(Attempt).where(Attempt.task_id == "TST-2"))
        assert attempt.outcome == "verified"
        assert attempt.checkpoint_sha
        assert await session.scalar(select(ValidationRun).where(ValidationRun.task_id == "TST-2")) is not None
        warning = await session.scalar(select(Event).where(Event.task_id == "TST-1", Event.type == "subtask.scope_warning"))
        assert warning.payload["child_id"] == "TST-2"
        assert warning.payload["attempt"] == 1
        if divergence == "files":
            assert warning.payload["paths"] == ["README.md"]
        else:
            assert warning.payload["kind"] == "declared_divergence"
    await engine.dispose()


@pytest.mark.asyncio
async def test_subtask_budget_overruns_do_not_consume_productive_retries(tmp_path: Path) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    package = {
        "id": "wp-1", "title": "Create feature", "position": 0,
        "objective": "Create feature.txt", "files": [{"path": "feature.txt", "mode": "create", "reason": "Output"}],
        "interfaces": ["feature.txt exists"], "changes": {"feature.txt": "Write done"},
        "constraints": [], "verification": {"commands": ["grep -q done feature.txt"], "success": "Exit zero"},
        "done_when": ["File contains done"], "budget": {"max_tool_calls": 2},
    }
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Create feature", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        session.add_all([project, parent, child, PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [package], "validation_commands": ["grep -q done feature.txt"]})])
        await session.commit()

    class Provider:
        calls = 0

        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            if profile.name == "advisor":
                return AgentResult(session_id, json.dumps({"action": "blocked", "diagnosis": "Human needed"}), (), 0)
            self.calls += 1
            if self.calls <= 2:
                for _ in range(201):
                    await on_event({"type": "tool_execution_start", "toolName": "read", "args": {"path": "README.md"}})
            Path(cwd, "feature.txt").write_text("wrong\n" if self.calls == 3 else "done\n")
            return AgentResult(session_id, "done", (), 0)

    pipeline = ImplementationPipeline(factory, Provider(), tmp_path / "artifacts")
    assert await pipeline.run("TST-2") == "validated"
    async with factory() as session:
        attempts = (await session.scalars(select(Attempt).where(Attempt.task_id == "TST-2").order_by(Attempt.number))).all()
        assert [attempt.outcome for attempt in attempts] == [
            "budget_exceeded", "budget_exceeded", "validation_failed", "verified"
        ]
    await engine.dispose()


@pytest.mark.asyncio
async def test_subtask_budget_retry_does_not_repack_partial_generated_files(tmp_path: Path) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    package = {
        "id": "wp-1", "title": "Create feature", "position": 0,
        "objective": "Create feature.txt", "files": [{"path": "feature.txt", "mode": "create", "reason": "Output"}],
        "interfaces": ["feature.txt exists"], "changes": {"feature.txt": "Write done"},
        "constraints": [], "verification": {"commands": ["test -f feature.txt"], "success": "Exit zero"},
        "done_when": ["File exists"], "budget": {"max_tool_calls": 2},
    }
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Create feature", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        plan = PlanRevision(task=child, revision=1, brief_markdown="Shared architecture", plan_markdown="Plan", metadata_json={"implementation_tasks": [package], "validation_commands": ["test -f feature.txt"]})
        session.add_all([project, parent, child, plan])
        await session.commit()

    class Provider:
        calls = 0

        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            self.calls += 1
            if self.calls == 1:
                Path(cwd, "feature.txt").write_text("partial\n" * 20_000)
                for _ in range(201):
                    await on_event({"type": "tool_execution_start", "toolName": "write", "args": {"path": "feature.txt"}})
                raise AssertionError("the 201st tool must be stopped")
            assert "Shared architecture" in instruction
            assert len(instruction) < 18_000
            return AgentResult(session_id, "done", (), 0)

    pipeline = ImplementationPipeline(factory, Provider(), tmp_path / "artifacts")
    assert await pipeline.run("TST-2") == "validated"
    async with factory() as session:
        attempts = (await session.scalars(select(Attempt).where(Attempt.task_id == "TST-2").order_by(Attempt.number))).all()
        assert [attempt.outcome for attempt in attempts] == ["budget_exceeded", "verified"]
        assert await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "context_pack.replan_required")) is None
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("commit", [False, True])
async def test_subtask_validates_before_retrying_a_response_without_changes(tmp_path: Path, commit: bool) -> None:
    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    package = {
        "id": "wp-1", "title": "Create feature", "position": 0,
        "objective": "Create feature.txt", "files": [{"path": "feature.txt", "mode": "create", "reason": "Output"}],
        "interfaces": ["feature.txt exists"], "changes": {"feature.txt": "Write done"},
        "constraints": [], "verification": {"commands": ["test -f feature.txt"], "success": "Exit zero"},
        "done_when": ["File exists"], "budget": {"max_tool_calls": 20},
    }
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Create feature", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        plan = PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [package], "validation_commands": ["test -f feature.txt"]})
        session.add_all([project, parent, child, plan])
        await session.commit()

    class Provider:
        calls = 0

        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            self.calls += 1
            if self.calls == 1:
                return AgentResult(session_id, "Ready for approval.", (), 0)
            Path(cwd, "feature.txt").write_text("done\n")
            if commit and self.calls == 2:
                git(Path(cwd), "add", "-A")
                git(Path(cwd), "commit", "-m", "Agent tested and committed")
            return AgentResult(session_id, "Implemented.", (), 0)

    provider = Provider()
    pipeline = ImplementationPipeline(factory, provider, tmp_path / "artifacts")
    assert await pipeline.run("TST-2") == "validated"
    assert provider.calls == 2
    async with factory() as session:
        attempts = (await session.scalars(select(Attempt).where(Attempt.task_id == "TST-2").order_by(Attempt.number))).all()
        assert [attempt.outcome for attempt in attempts] == ["validation_failed", "verified"]
        assert await session.scalar(select(ValidationRun.id).where(ValidationRun.attempt_id == attempts[-1].id).limit(1))
        assert attempts[-1].checkpoint_sha == git(repository, "rev-parse", "HEAD")
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("commit", [False, True])
@pytest.mark.parametrize("remove_existing", [False, True])
async def test_subtask_retry_receives_validation_failure_output(tmp_path: Path, commit: bool, remove_existing: bool) -> None:
    repository = repository_at(tmp_path / "repo")
    if remove_existing:
        (repository / "obsolete.txt").write_text("obsolete\n")
        git(repository, "add", "obsolete.txt")
    checker = repository / "check.sh"
    checker.write_text("#!/bin/sh\ngrep -qx good feature.txt || { echo EXPECTED_GOOD_CONTENT; exit 1; }\n")
    checker.chmod(0o755)
    git(repository, "add", "check.sh")
    git(repository, "commit", "-m", "add checker")
    git(repository, "branch", "-f", "carlo-Dev", "HEAD")
    engine, factory = await empty_orchestration_store()
    package = {
        "id": "wp-1", "title": "Create feature", "position": 0,
        "objective": "Create feature.txt", "files": [{"path": "feature.txt", "mode": "create", "reason": "Output"}],
        "interfaces": ["feature.txt contains good"], "changes": {"feature.txt": "Write good"},
        "constraints": [], "verification": {"commands": ["./check.sh"], "success": "Exit zero"},
        "done_when": ["Checker passes"], "budget": {"max_tool_calls": 20},
    }
    if remove_existing:
        package["files"].append({"path": "obsolete.txt", "mode": "edit", "reason": "Remove obsolete input"})
        package["changes"]["obsolete.txt"] = "Remove obsolete input"
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Create feature", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        session.add_all([project, parent, child, PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [package]})])
        await session.commit()

    class Provider:
        calls = 0

        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            self.calls += 1
            if self.calls == 1:
                if remove_existing:
                    Path(cwd, "obsolete.txt").unlink()
                Path(cwd, "feature.txt").write_text("bad\n")
            else:
                assert "EXPECTED_GOOD_CONTENT" in instruction
                if remove_existing:
                    assert not Path(cwd, "obsolete.txt").exists()
                Path(cwd, "feature.txt").write_text("good\n")
            if commit:
                git(Path(cwd), "add", "-A")
                git(Path(cwd), "commit", "-m", "Agent result")
            return AgentResult(session_id, "Implemented.", (), 0)

    provider = Provider()
    assert await ImplementationPipeline(factory, provider, tmp_path / "artifacts").run("TST-2") == "validated"
    assert provider.calls == 2
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("baseline_source", ["verified", "predecessor", "parent_start"])
@pytest.mark.parametrize("existing_start", [False, True])
async def test_subtask_validates_existing_commit_after_restart(tmp_path: Path, baseline_source: str, existing_start: bool) -> None:
    repository = repository_at(tmp_path / "repo")
    checkout = await GitWorkspace(repository, "carlo-Dev").prepare("TST-1", "Parent")
    if baseline_source != "parent_start":
        (repository / "previous.txt").write_text("previous completed slice\n")
        git(repository, "add", "-A")
        git(repository, "commit", "-m", "Previous verified work")
    baseline = git(repository, "rev-parse", "HEAD")
    (repository / "feature.txt").write_text("done\n")
    git(repository, "add", "-A")
    git(repository, "commit", "-m", "Unverified agent work")
    unverified = git(repository, "rev-parse", "HEAD")
    engine, factory = await empty_orchestration_store()
    package = {
        "id": "wp-1", "title": "Create feature", "position": 0,
        "objective": "Create feature.txt", "files": [{"path": "feature.txt", "mode": "create", "reason": "Output"}],
        "interfaces": ["Feature exists"], "changes": {"feature.txt": "Write done"},
        "constraints": [], "verification": {"commands": ["grep -qx done feature.txt"], "success": "Exit zero"},
        "done_when": ["Feature exists"], "budget": {"max_tool_calls": 20},
    }
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Create feature", parent=parent,
            subtask_position=1 if baseline_source == "predecessor" else 0,
            status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1,
            branch_name=checkout.branch, worktree_path=str(repository), checkpoint_sha=unverified)
        session.add_all([project, parent, child, PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={"implementation_tasks": [package]})])
        await session.flush()
        if existing_start:
            session.add(Event(task=parent, type="git.task_started", payload={"checkpoint": baseline}))
        if baseline_source == "verified":
            session.add(Attempt(task_id=child.id, number=1, instruction="Previous slice", outcome="verified", checkpoint_sha=baseline))
        if baseline_source == "predecessor":
            session.add(Task(id="TST-3", project=project, sequence=3, title="Previous", goal="Previous", parent=parent,
                subtask_position=0, status=TaskStatus.DONE, stage=TaskStage.COMPLETE, checkpoint_sha=baseline))
        session.add(Attempt(task_id=child.id, number=2, instruction="Interrupted validation", outcome="validation_failed", checkpoint_sha=unverified))
        await session.commit()

    class Provider:
        calls = 0

        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            assert profile.name == "implementation"
            self.calls += 1
            return AgentResult(session_id, "Changes already committed; ready to validate.", (), 0)

    provider = Provider()
    assert await ImplementationPipeline(factory, provider, tmp_path / "artifacts").run("TST-2") == "validated"
    assert provider.calls == 1
    async with factory() as session:
        attempt = await session.scalar(select(Attempt).where(Attempt.task_id == "TST-2").order_by(Attempt.number.desc()).limit(1))
        assert attempt.outcome == "verified"
        if existing_start:
            assert attempt.checkpoint_sha == unverified
        else:
            assert git(repository, "merge-base", "--is-ancestor", unverified, attempt.checkpoint_sha) == ""
        assert await session.scalar(select(ValidationRun.id).where(ValidationRun.attempt_id == attempt.id).limit(1))
    await engine.dispose()


def test_fewer_failures_is_progress() -> None:
    previous = ValidationSnapshot(failures=7, completed_steps=1)
    current = ValidationSnapshot(failures=2, completed_steps=1)
    assert assess_progress(previous, current).is_progress


def test_later_validation_step_is_progress() -> None:
    previous = ValidationSnapshot(failures=1, completed_steps=1)
    current = ValidationSnapshot(failures=1, completed_steps=2)
    assert assess_progress(previous, current).is_progress


def test_repeated_fingerprint_diff_and_strategy_is_stalled() -> None:
    history = [
        AttemptSignal("abc", "diff1", "fix parser"),
        AttemptSignal("abc", "diff1", "fix parser"),
    ]
    assert detect_stall(history).reason == "repeated_outcome"


def test_two_state_oscillation_is_stalled() -> None:
    history = [
        AttemptSignal("a", "1", "first"),
        AttemptSignal("b", "2", "second"),
        AttemptSignal("a", "1", "first"),
        AttemptSignal("b", "2", "second"),
    ]
    assert detect_stall(history).reason == "oscillation"


def test_fingerprint_ignores_paths_and_line_numbers() -> None:
    first = fingerprint(1, "/tmp/one/app.py:42: AssertionError")
    second = fingerprint(1, "/other/two/app.py:91: AssertionError")
    assert first == second


def test_major_deviation_is_extracted_from_provider_output() -> None:
    deviation = major_deviation(
        json.dumps(
            {
                "major_deviation": {
                    "summary": "Public API must change",
                    "reason": "Existing interface cannot support the goal",
                }
            }
        )
    )
    assert deviation == {
        "summary": "Public API must change",
        "reason": "Existing interface cannot support the goal",
    }


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        (
            {
                "implementation_tasks": [
                    {
                        "title": "Add endpoint",
                        "prompt": "Reuse the existing API boundary.",
                        "intervention_points": ["backend/carlo/api.py:create_app"],
                    }
                ]
            },
            '"prompt": "Reuse the existing API boundary."',
        ),
        ({}, "Implementation tasks:\n[]"),
    ],
)
def test_implementation_instruction_preserves_structured_plan_tasks(
    metadata: dict, expected: str
) -> None:
    task = Task(id="CAR-1", goal="Add health endpoint")
    plan = PlanRevision(plan_markdown="Concise approved overview", metadata_json=metadata)

    instruction = ImplementationPipeline._implementation_instruction(task, plan, "follow plan")

    assert expected in instruction


def test_child_implementation_instruction_contains_prompt_once() -> None:
    prompt = "Implement only the import workflow."
    task = Task(id="CAR-2", goal=prompt, parent_task_id="CAR-1")
    plan = PlanRevision(
        plan_markdown=prompt,
        metadata_json={"implementation_tasks": [{"title": "Import", "prompt": prompt}]},
    )

    instruction = ImplementationPipeline._implementation_instruction(task, plan, "approved_plan")

    assert instruction.count(prompt) == 1


@pytest.mark.asyncio
async def test_truncated_output_never_reaches_passing_regression_validation(tmp_path: Path, monkeypatch) -> None:
    from tests.test_provider import _output_limit_provider

    repository = repository_at(tmp_path / "repo")
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository), integration_branch="carlo-Dev")
        task = Task(
            id="TST-1", project=project, sequence=1, title="Translations", goal="Create the catalog",
            status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING, approved_plan_revision=1,
        )
        session.add_all([project, task, PlanRevision(
            task=task, revision=1, brief_markdown="Brief", plan_markdown="Create the catalog",
            metadata_json={"validation_commands": ["touch validation-ran.txt"]},
        )])
        await session.commit()

    provider, calls_path = _output_limit_provider(tmp_path, always_truncate=True)
    monkeypatch.setattr(provider, "_runtime", lambda *args, **kwargs: (None, {}, ()))
    pipeline = ImplementationPipeline(factory, provider, tmp_path / "artifacts")
    try:
        assert await pipeline.run("TST-1") == "failed"

        assert not (repository / "validation-ran.txt").exists()
        assert (repository / "catalog.txt").read_text() == "partial work"
        async with factory() as session:
            assert await session.scalar(select(func.count(ValidationRun.id))) == 0
            attempts = list(await session.scalars(select(Attempt).order_by(Attempt.number)))
            assert [attempt.outcome for attempt in attempts] == ["output_limit_reached"] * 2
            assert all(attempt.checkpoint_sha is None for attempt in attempts)
            task = await session.get(Task, "TST-1")
            assert task.stage == TaskStage.IMPLEMENTING
            assert len(calls_path.read_text().splitlines()) == 2
            assert attempts[0].provider_session_id != attempts[1].provider_session_id
            assert "narrowest incomplete check" in attempts[1].instruction
            usage = (await session.scalars(select(Event).where(Event.type == "model.usage"))).all()
            assert len(usage) == 2
            assert all(event.payload["cost_usd"] is None for event in usage)
            assert all(event.payload["stop_reason"] == "length" and event.payload["output_tokens"] == 16384 for event in usage)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery_succeeds", [True, False])
async def test_context_limit_rolls_over_to_a_focused_subtask_attempt(
    tmp_path: Path, recovery_succeeds: bool,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "test@example.com"],
        check=True,
    )
    (repository / "README.md").write_text("base\n")
    subprocess.run(["git", "-C", str(repository), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-m", "base"], check=True)
    subprocess.run(["git", "-C", str(repository), "branch", "carlo-Dev"], check=True)
    initial_integration = git(repository, "rev-parse", "carlo-Dev")

    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE events, validation_runs, escalations, attempts, "
                "plan_revisions, tasks, projects, agent_profiles RESTART IDENTITY CASCADE"
            )
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    command = "python3 -c \"from pathlib import Path; assert Path('feature.txt').read_text() == 'done'\""
    async with factory() as session:
        profiles = await add_managed_profiles(session, "implementation", "advisor")
        project = Project(
            name="CARLO",
            key="CAR",
            repository_path=str(repository),
            integration_branch="carlo-Dev",
        )
        task = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="Feature",
            goal="Finish the focused subtask",
            status="READY",
            stage="QUEUED",
            approved_plan_revision=1,
        )
        plan = PlanRevision(
            task=task,
            revision=1,
            brief_markdown="Brief",
            plan_markdown="FULL PLAN MUST NOT BE RESENT",
            metadata_json={
                "implementation_tasks": [{"prompt": "ALL PLAN TASKS"}],
                "validation_commands": [command],
            },
        )
        session.add_all([project, task, plan])
        await session.commit()

    class Provider:
        def __init__(self) -> None:
            self.instructions: list[str] = []
            self.sessions: list[str] = []

        async def run(
            self,
            profile: AgentProfile,
            instruction: str,
            cwd: str,
            session_id: str,
            on_event=None,
        ) -> AgentResult:
            self.instructions.append(instruction)
            self.sessions.append(session_id)
            if len(self.instructions) == 1:
                Path(cwd, "feature.txt").write_text("done" if recovery_succeeds else "partial")
                raise ContextLimitError("Prompt too long")
            if not recovery_succeeds:
                raise ContextLimitError("Still too long")
            assert Path(cwd, "feature.txt").read_text() == "done"
            return AgentResult(session_id, "complete", (), 0)

        async def stop(self, session_id: str) -> None:
            return None

        def status(self, session_id: str) -> str:
            return "idle"

    provider = Provider()
    pipeline = ImplementationPipeline(
        factory, provider, tmp_path / "artifacts", max_attempts=5
    )

    assert await Orchestrator(engine, factory, pipeline.run).run_next() == "CAR-1"

    assert provider.sessions == ["CAR-1-implementation-1", "CAR-1-implementation-2"]
    assert "FULL PLAN MUST NOT BE RESENT" in provider.instructions[0]
    assert "Finish the focused subtask" in provider.instructions[1]
    assert "FULL PLAN MUST NOT BE RESENT" not in provider.instructions[1]
    assert "ALL PLAN TASKS" not in provider.instructions[1]
    async with factory() as session:
        task = await session.get(Task, "CAR-1")
        attempts = (await session.scalars(select(Attempt).order_by(Attempt.number))).all()
        context_events = (
            await session.scalars(
                select(Event).where(
                    Event.task_id == "CAR-1", Event.type == "execution.context_limit"
                )
            )
        ).all()
        assert task is not None
        assert task.status.value == ("DONE" if recovery_succeeds else "FAILED")
        assert [attempt.outcome for attempt in attempts] == (
            ["context_limit", "verified"]
            if recovery_succeeds
            else ["context_limit", "context_limit"]
        )
        assert attempts[0].checkpoint_sha
        integration_tip = git(repository, "rev-parse", "carlo-Dev")
        if recovery_succeeds:
            assert integration_tip == task.checkpoint_sha
        else:
            assert task.checkpoint_sha
            assert integration_tip == initial_integration
        assert len(context_events) == (1 if recovery_succeeds else 2)
    await engine.dispose()


@pytest.mark.asyncio
async def test_standalone_completion_promotes_integration_branch(
    tmp_path: Path,
) -> None:
    repository = repository_at(tmp_path / "repo")
    workspace = GitWorkspace(repository, "carlo-Dev")
    checkout = await workspace.prepare("CAR-1", "Feature")
    (repository / "feature.txt").write_text("done\n")
    checkpoint = await workspace.checkpoint(checkout, "validated")
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(
            name="CARLO",
            key="CAR",
            repository_path=str(repository),
            integration_branch="carlo-Dev",
        )
        task = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="Feature",
            goal="Feature",
            status=TaskStatus.IN_PROGRESS,
            stage=TaskStage.VALIDATING,
            branch_name=checkout.branch,
            worktree_path=str(repository),
            checkpoint_sha=checkpoint,
        )
        session.add_all([project, task])
        await session.commit()

    async def unused_runner(task_id: str) -> str:
        raise AssertionError(task_id)

    await Orchestrator(engine, factory, unused_runner)._finish("CAR-1", "validated")

    async with factory() as session:
        task = await session.get(Task, "CAR-1")
        events = (
            await session.scalars(select(Event).where(Event.task_id == "CAR-1"))
        ).all()
        assert task is not None
        assert task.status == TaskStatus.DONE
        assert git(repository, "rev-parse", "carlo-Dev") == checkpoint
        assert git(repository, "branch", "--show-current") == "CAR-1_feature"
        assert any(
            event.type == "git.integration_promoted"
            and event.payload
            == {"integration_branch": "carlo-Dev", "checkpoint": checkpoint}
            for event in events
        )

    next_checkout = await GitWorkspace(repository, "carlo-Dev").prepare(
        "CAR-2", "Next Feature"
    )
    assert next_checkout.branch == "CAR-2_nextfeature"
    assert git(repository, "merge-base", "--is-ancestor", checkpoint, "HEAD") == ""
    await engine.dispose()


@pytest.mark.asyncio
async def test_last_subtask_promotes_parent_checkpoint(tmp_path: Path) -> None:
    repository = repository_at(tmp_path / "repo")
    workspace = GitWorkspace(repository, "carlo-Dev")
    checkout = await workspace.prepare("CAR-1", "Parent Feature")
    (repository / "first.txt").write_text("first\n")
    first_checkpoint = await workspace.checkpoint(checkout, "first validated")
    (repository / "second.txt").write_text("second\n")
    second_checkpoint = await workspace.checkpoint(checkout, "second validated")
    assert git(repository, "rev-parse", "carlo-Dev") != second_checkpoint

    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(
            name="CARLO",
            key="CAR",
            repository_path=str(repository),
            integration_branch="carlo-Dev",
        )
        parent = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="Parent Feature",
            goal="Parent",
            status=TaskStatus.IN_PROGRESS,
            stage=TaskStage.IMPLEMENTING,
        )
        first = Task(
            id="CAR-2",
            project=project,
            parent_task_id="CAR-1",
            subtask_position=0,
            sequence=2,
            title="First",
            goal="First",
            status=TaskStatus.DONE,
            stage=TaskStage.COMPLETE,
            branch_name=checkout.branch,
            worktree_path=str(repository),
            checkpoint_sha=first_checkpoint,
        )
        second = Task(
            id="CAR-3",
            project=project,
            parent_task_id="CAR-1",
            subtask_position=1,
            sequence=3,
            title="Second",
            goal="Second",
            status=TaskStatus.IN_PROGRESS,
            stage=TaskStage.VALIDATING,
            branch_name=checkout.branch,
            worktree_path=str(repository),
            checkpoint_sha=second_checkpoint,
        )
        session.add_all([project, parent, first, second])
        await session.commit()

    async def unused_runner(task_id: str) -> str:
        raise AssertionError(task_id)

    await Orchestrator(engine, factory, unused_runner)._finish("CAR-3", "validated")

    async with factory() as session:
        parent = await session.get(Task, "CAR-1")
        first = await session.get(Task, "CAR-2")
        second = await session.get(Task, "CAR-3")
        promotions = (
            await session.scalars(
                select(Event).where(Event.type == "git.integration_promoted")
            )
        ).all()
        assert parent is not None and parent.status == TaskStatus.DONE
        assert first is not None and first.status == TaskStatus.DONE
        assert second is not None and second.status == TaskStatus.DONE
        assert parent.checkpoint_sha == second_checkpoint
        assert git(repository, "rev-parse", "carlo-Dev") == second_checkpoint
        assert [(event.task_id, event.payload) for event in promotions] == [
            (
                "CAR-1",
                {
                    "integration_branch": "carlo-Dev",
                    "checkpoint": second_checkpoint,
                },
            )
        ]
    await engine.dispose()


@pytest.mark.asyncio
async def test_diverged_integration_blocks_completion_without_looping(
    tmp_path: Path,
) -> None:
    repository = repository_at(tmp_path / "repo")
    workspace = GitWorkspace(repository, "carlo-Dev")
    checkout = await workspace.prepare("CAR-1", "Feature")
    (repository / "feature.txt").write_text("done\n")
    checkpoint = await workspace.checkpoint(checkout, "validated")
    git(repository, "switch", "carlo-Dev")
    (repository / "other.txt").write_text("other\n")
    git(repository, "add", "other.txt")
    git(repository, "commit", "-m", "diverged")
    diverged_sha = git(repository, "rev-parse", "HEAD")
    git(repository, "switch", checkout.branch)

    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(
            name="CARLO",
            key="CAR",
            repository_path=str(repository),
            integration_branch="carlo-Dev",
        )
        task = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="Feature",
            goal="Feature",
            status=TaskStatus.IN_PROGRESS,
            stage=TaskStage.VALIDATING,
            branch_name=checkout.branch,
            worktree_path=str(repository),
            checkpoint_sha=checkpoint,
        )
        session.add_all([project, task])
        await session.commit()

    async def unused_runner(task_id: str) -> str:
        raise AssertionError(task_id)

    orchestrator = Orchestrator(engine, factory, unused_runner)
    await orchestrator._finish("CAR-1", "validated")

    async with factory() as session:
        task = await session.get(Task, "CAR-1")
        events = (
            await session.scalars(select(Event).where(Event.task_id == "CAR-1"))
        ).all()
        assert task is not None
        assert task.status == TaskStatus.IN_PROGRESS
        assert task.stage == TaskStage.BLOCKED
        assert git(repository, "rev-parse", "carlo-Dev") == diverged_sha
        assert git(repository, "rev-parse", task.branch_name) == task.checkpoint_sha
        assert any(
            event.type == "git.integration_promotion_failed"
            and "diverged" in event.payload["error"]
            for event in events
        )
    assert await orchestrator.run_next() is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_fresh_checkout_retry_uses_the_parent_branch_and_full_plan(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "test@example.com"],
        check=True,
    )
    (repository / "README.md").write_text("base\n")
    subprocess.run(["git", "-C", str(repository), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-m", "base"], check=True)
    subprocess.run(["git", "-C", str(repository), "branch", "carlo-Dev"], check=True)

    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE events, validation_runs, escalations, attempts, "
                "plan_revisions, tasks, projects, agent_profiles RESTART IDENTITY CASCADE"
            )
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        profiles = await add_managed_profiles(session, "implementation", "advisor")
        implementation = profiles["implementation"]
        escalation = profiles["advisor"]
        project = Project(
            name="CARLO",
            key="CAR",
            repository_path=str(repository),
            integration_branch="carlo-Dev",
        )
        parent = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="Parent Feature",
            goal="Complete the parent feature",
            status="IN_PROGRESS",
            stage="IMPLEMENTING",
        )
        task = Task(
            id="CAR-2",
            project=project,
            sequence=2,
            title="Child Feature",
            goal="Create feature.txt",
            status="READY",
            stage="QUEUED",
            approved_plan_revision=2,
            parent=parent,
            subtask_position=0,
        )
        plan = PlanRevision(
            task=task,
            revision=2,
            brief_markdown="Brief",
            plan_markdown="Plan",
            metadata_json={
                "skills": [], "validation_commands": ["test -f feature.txt"],
                "implementation_tasks": [{
                    "id": "wp-1", "title": "Child Feature", "position": 0,
                    "objective": "Create feature.txt",
                    "files": [{"path": "feature.txt", "mode": "create", "reason": "Requested output"}],
                    "interfaces": ["feature.txt exists after implementation"],
                    "changes": {"feature.txt": "Write fresh content"},
                    "constraints": [],
                    "verification": {"commands": ["test -f feature.txt"], "success": "File exists"},
                    "done_when": ["File is present"], "budget": {"max_tool_calls": 20},
                }],
            },
        )
        session.add_all([implementation, escalation, project, parent, task, plan])
        await session.flush()
        session.add_all(
            [
                *[
                    Attempt(
                        task_id=task.id,
                        number=number,
                        profile_id=implementation.id,
                        instruction="failed cycle",
                        outcome="validation_failed",
                    )
                    for number in range(1, 4)
                ],
                Event(
                    task=task,
                    type="task.retry.started",
                    payload={"previous_attempt": 3, "fresh_checkout": True},
                ),
            ]
        )
        await session.commit()

    class Provider:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            assert instruction.count("Create feature.txt") == 1
            Path(cwd, "feature.txt").write_text("fresh\n")
            return AgentResult(session_id, "done", (), 0)

        async def stop(self, session_id: str) -> None:
            return None

        def status(self, session_id: str) -> str:
            return "idle"

    pipeline = ImplementationPipeline(
        factory, Provider(), tmp_path / "artifacts", max_attempts=1
    )
    await Orchestrator(engine, factory, pipeline.run).run_next()

    async with factory() as session:
        reworked = await session.get(Task, "CAR-2")
        assert reworked is not None
        assert reworked.status.value == "DONE"
        assert reworked.branch_name == "CAR-1_parentfeature"
        assert reworked.worktree_path == str(repository.resolve())
        attempts = (
            await session.scalars(select(Attempt).order_by(Attempt.number))
        ).all()
        assert [attempt.number for attempt in attempts] == [1, 2, 3, 4]
    await engine.dispose()


@pytest.mark.asyncio
async def test_subtask_retry_reuses_worktree_with_focused_instruction(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "test@example.com"],
        check=True,
    )
    (repository / "README.md").write_text("base\n")
    subprocess.run(["git", "-C", str(repository), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-m", "base"], check=True)
    subprocess.run(["git", "-C", str(repository), "branch", "carlo-Dev"], check=True)
    workspace = GitWorkspace(repository, "carlo-Dev")
    worktree = await workspace.prepare("CAR-2", "Child")
    Path(worktree.path, "feature.txt").write_text("partial")
    checkpoint = await workspace.checkpoint(worktree, "partial child")

    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE events, validation_runs, escalations, attempts, "
                "plan_revisions, tasks, projects, agent_profiles RESTART IDENTITY CASCADE"
            )
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    command = "python3 -c \"from pathlib import Path; assert Path('feature.txt').read_text() == 'done'\""
    async with factory() as session:
        profiles = await add_managed_profiles(session, "implementation", "advisor")
        implementation = profiles["implementation"]
        project = Project(
            name="CARLO",
            key="CAR",
            repository_path=str(repository),
            integration_branch="carlo-Dev",
        )
        task = Task(
            id="CAR-2",
            project=project,
            sequence=2,
            title="Child",
            goal="Finish only this child",
            status="READY",
            stage="QUEUED",
            approved_plan_revision=1,
            branch_name=worktree.branch,
            worktree_path=str(worktree.path),
            checkpoint_sha=checkpoint,
        )
        plan = PlanRevision(
            task=task,
            revision=1,
            brief_markdown="Brief",
            plan_markdown="FULL PLAN MUST NOT BE RESENT",
            metadata_json={"validation_commands": [command]},
        )
        session.add_all([project, task, plan])
        await session.flush()
        session.add_all(
            [
                Attempt(
                    task_id=task.id,
                    number=3,
                    profile_id=implementation.id,
                    instruction="Previous attempt",
                    outcome="validation_failed",
                ),
                Event(
                    task=task,
                    type="task.retry.started",
                    payload={"previous_attempt": 3, "checkpoint": checkpoint},
                ),
            ]
        )
        await session.commit()

    class Provider:
        def __init__(self) -> None:
            self.instruction = ""
            self.cwd = ""
            self.session_id = ""

        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            self.instruction = instruction
            self.cwd = cwd
            self.session_id = session_id
            assert Path(cwd, "feature.txt").read_text() == "partial"
            Path(cwd, "feature.txt").write_text("done")
            return AgentResult(session_id, "done", (), 0)

        async def stop(self, session_id: str) -> None:
            return None

        def status(self, session_id: str) -> str:
            return "idle"

    provider = Provider()
    pipeline = ImplementationPipeline(
        factory, provider, tmp_path / "artifacts", max_attempts=1
    )

    assert await Orchestrator(engine, factory, pipeline.run).run_next() == "CAR-2"
    assert provider.cwd == str(worktree.path)
    assert provider.session_id == "CAR-2-implementation-4"
    assert "Finish only this child" in provider.instruction
    assert "FULL PLAN MUST NOT BE RESENT" not in provider.instruction
    async with factory() as session:
        retried = await session.get(Task, "CAR-2")
        assert retried is not None and retried.status.value == "DONE"
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("expert_resume", [False, True])
@pytest.mark.parametrize("root_action", ["retry", "escalate"])
async def test_stall_escalates_then_local_validation_completes(
    tmp_path: Path, expert_resume: bool, root_action: str,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "test@example.com"],
        check=True,
    )
    (repository / "README.md").write_text("base\n")
    subprocess.run(["git", "-C", str(repository), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-m", "base"], check=True)
    subprocess.run(["git", "-C", str(repository), "branch", "carlo-Dev"], check=True)

    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE events, validation_runs, escalations, attempts, "
                "plan_revisions, tasks, projects, agent_profiles RESTART IDENTITY CASCADE"
            )
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    command = (
        "python3 -c \"from pathlib import Path; "
        "assert Path('feature.txt').read_text() == 'ok'\""
    )
    async with factory() as session:
        profiles = await add_managed_profiles(session, "implementation", "advisor", "coder-expert")
        profiles["implementation"].execution_policy = {"max_attempts": 2, "max_escalations": 2}
        profiles["advisor"].execution_policy = {"max_attempts": 2}
        profiles["coder-expert"].execution_policy = {"max_attempts": 1, "max_escalations": 0}
        implementation = profiles["implementation"]
        escalation = profiles["advisor"]
        project = Project(
            name="CARLO",
            key="CAR",
            repository_path=str(repository),
            integration_branch="carlo-Dev",
        )
        task = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="Feature",
            goal="Create a valid feature file",
            status="READY",
            stage="QUEUED",
            approved_plan_revision=1,
        )
        plan = PlanRevision(
            task=task,
            revision=1,
            brief_markdown="# Brief\nUse the repository.",
            plan_markdown="# Plan\nCreate feature.txt.",
            metadata_json={"skills": ["carlo-ui-design"], "validation_commands": [command]},
        )
        session.add_all([implementation, escalation, project, task, plan])
        await session.flush()
        if expert_resume:
            session.add_all([
                Attempt(task_id=task.id, profile_id=implementation.id, number=number,
                        instruction="Previous implementation", outcome="validation_failed")
                for number in (1, 2)
            ])
            session.add(Event(task_id=task.id, type="escalation.agent_selected", payload={"profile_id": profiles["coder-expert"].id, "profile": "coder-expert"}))
        await session.commit()

    class Provider:
        def __init__(self) -> None:
            self.implementation_calls = 0
            self.models_seen = []
            self.escalation_instruction = ""
            self.advisor_calls = 0
            self.implementation_skills: tuple[str, ...] = ()

        async def run(
            self,
            profile: AgentProfile,
            instruction: str,
            cwd: str,
            session_id: str,
            on_event=None,
        ) -> AgentResult:
            if profile.name == "advisor":
                self.escalation_instruction = instruction
                self.advisor_calls += 1
                return AgentResult(
                    session_id,
                    json.dumps({"diagnosis": None if root_action == "escalate" and self.advisor_calls == 1 else "Worker repeats the same unsuccessful approach" if root_action == "escalate" else "Necessary strategy correction", "strategy": "write ok", "action": root_action}),
                    (),
                    0,
                )
            self.models_seen.append(profile.resolved_model.external_id)
            if self.implementation_calls == 0:
                async with factory() as session:
                    model = await session.get(AvailableModel, implementation.available_model_id)
                    model.external_id = "updated-implementation"
                    await session.commit()
            self.implementation_calls += 1
            self.implementation_skills = profile.skills
            Path(cwd, "feature.txt").write_text(
                "broken" if self.implementation_calls < 3 else "ok"
            )
            return AgentResult(
                session_id,
                "implementation complete",
                (),
                0,
                ("carlo-ui-design",),
            )

        async def stop(self, session_id: str) -> None:
            return None

        def status(self, session_id: str) -> str:
            return "idle"

    provider = Provider()
    pipeline = ImplementationPipeline(
        factory, provider, tmp_path / "artifacts", max_attempts=5
    )
    assert await Orchestrator(engine, factory, pipeline.run).run_next() == "CAR-1"

    if expert_resume:
        assert provider.implementation_calls == 1
        assert provider.escalation_instruction == ""
        async with factory() as session:
            last = await session.scalar(select(Attempt).where(Attempt.task_id == "CAR-1").order_by(Attempt.number.desc()).limit(1))
            assert last.number == 3 and last.profile_id == profiles["coder-expert"].id
        await engine.dispose()
        return
    assert provider.advisor_calls == (2 if root_action == "escalate" else 1)
    assert provider.models_seen == ["test-model", "updated-implementation", "updated-implementation"]
    async with factory() as session:
        task = await session.get(Task, "CAR-1")
        assert task.status.value == "DONE"
        assert task.branch_name == "CAR-1_feature"
        assert task.checkpoint_sha
        assert await session.scalar(select(func.count(Attempt.id))) == 3
        assert await session.scalar(select(func.count(Escalation.id))) == 1
        assert await session.scalar(select(func.count(ValidationRun.id))) == 3
        attempts = (await session.scalars(select(Attempt).order_by(Attempt.number))).all()
        assert attempts[-1].profile_id == profiles["coder-expert" if root_action == "escalate" else "implementation"].id
        assert "write ok" in attempts[-1].instruction
        assert all(attempt.artifact_path and Path(attempt.artifact_path).is_file() for attempt in attempts)
        completed = await session.scalar(
            select(Event)
            .where(Event.type == "agent.completed")
            .order_by(Event.sequence.desc())
        )
        assert completed is not None
        assert completed.payload["skills"] == ["carlo-ui-design"]
    assert "repeated_outcome" in provider.escalation_instruction
    assert provider.implementation_calls == 3
    assert provider.implementation_skills == ("carlo-runtime", "carlo-ui-design")
    await engine.dispose()


@pytest.mark.asyncio
async def test_recovery_resumes_validation_without_rerunning_provider(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "test@example.com"],
        check=True,
    )
    (repository / "README.md").write_text("base\n")
    subprocess.run(["git", "-C", str(repository), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-m", "base"], check=True)
    subprocess.run(["git", "-C", str(repository), "branch", "carlo-Dev"], check=True)
    worktree = await GitWorkspace(repository, "carlo-Dev").prepare(
        "CAR-1", "Recover"
    )
    (worktree.path / "feature.txt").write_text("ok")

    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE events, validation_runs, escalations, attempts, "
                "plan_revisions, tasks, projects, agent_profiles RESTART IDENTITY CASCADE"
            )
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    command = (
        "python3 -c \"from pathlib import Path; "
        "assert Path('feature.txt').read_text() == 'ok'\""
    )
    async with factory() as session:
        profiles = await add_managed_profiles(session, "implementation", "advisor")
        implementation = profiles["implementation"]
        escalation = profiles["advisor"]
        project = Project(
            name="CARLO", key="CAR", repository_path=str(repository), integration_branch="carlo-Dev"
        )
        task = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="Recover",
            goal="Resume validation",
            status="IN_PROGRESS",
            stage="VALIDATING",
            approved_plan_revision=1,
            branch_name=worktree.branch,
            worktree_path=str(worktree.path),
        )
        plan = PlanRevision(
            task=task,
            revision=1,
            brief_markdown="Brief",
            plan_markdown="Plan",
            metadata_json={"skills": [], "validation_commands": [command]},
        )
        session.add_all([implementation, escalation, project, task, plan])
        await session.flush()
        session.add(
            Attempt(
                task_id=task.id,
                number=1,
                profile_id=implementation.id,
                provider_session_id="CAR-1-implementation-1",
                instruction="Implement",
                outcome="completed",
            )
        )
        await session.commit()

    class Provider:
        async def run(self, *args, **kwargs):
            raise AssertionError("provider must not run during validation recovery")

        async def stop(self, session_id: str) -> None:
            return None

        def status(self, session_id: str) -> str:
            return "idle"

    pipeline = ImplementationPipeline(factory, Provider(), tmp_path / "artifacts")
    assert await pipeline.run("CAR-1") == "validated"
    async with factory() as session:
        task = await session.get(Task, "CAR-1")
        assert task.checkpoint_sha
        assert await session.scalar(select(func.count(ValidationRun.id))) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_stop_kills_running_provider_step() -> None:
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text(
                "TRUNCATE events, validation_runs, escalations, attempts, "
                "plan_revisions, tasks, projects RESTART IDENTITY CASCADE"
            )
        )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    class _NullProvider:
        pass

    pipeline = ImplementationPipeline(
        factory, _NullProvider(), Path("/tmp/carlo-test-art")
    )

    async with factory() as session:
        project = Project(
            name="X",
            key="X",
            repository_path=f"/tmp/x-{uuid.uuid4().hex}.git",
            integration_branch="main",
        )
        task = Task(
            id="CAR-KILL",
            project=project,
            sequence=1,
            title="Kill me",
            goal="do work",
            status="IN_PROGRESS",
            stage="IMPLEMENTING",
        )
        session.add_all([project, task])
        await session.commit()

    handler = pipeline._pi_step_handler("CAR-KILL")
    handler_event: dict = {"type": "response", "output": "thinking\x00 hard"}

    await handler(handler_event)  # task IN_PROGRESS -> emits pi.step
    async with factory() as session:
        task = await session.get(Task, "CAR-KILL")
        task.status = "READY"
        task.stage = "QUEUED"
        await session.commit()

    with pytest.raises(TaskStopRequested):
        await handler(handler_event)  # stopped -> kill request

    async with factory() as session:
        event = await session.scalar(
            select(Event).where(Event.task_id == "CAR-KILL", Event.type == "pi.step")
        )
        assert event is not None
        assert event.payload["summary"] == "thinking hard"
    await engine.dispose()


@pytest.mark.asyncio
async def test_failed_root_task_blocks_a_later_root_task_in_the_same_project() -> None:
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(name="CARLO", key="CAR", repository_path="/tmp/unused")
        first = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="First",
            goal="First",
            status=TaskStatus.FAILED,
            stage=TaskStage.BLOCKED,
        )
        second = Task(
            id="CAR-2",
            project=project,
            sequence=2,
            title="Second",
            goal="Second",
            status=TaskStatus.READY,
            stage=TaskStage.QUEUED,
        )
        session.add_all([project, first, second])
        await session.commit()

    async def unused_runner(task_id: str) -> str:
        raise AssertionError(task_id)

    orchestrator = Orchestrator(engine, factory, unused_runner)
    assert await orchestrator._claim_next() is None

    async with factory() as session:
        first_task = await session.get(Task, "CAR-1")
        first_task.status, first_task.stage = TaskStatus.DONE, TaskStage.COMPLETE
        await session.commit()

    assert await orchestrator._claim_next() == "CAR-2"
    await engine.dispose()


@pytest.mark.asyncio
async def test_unresolved_earlier_root_blocks_a_later_roots_subtask_from_dispatch() -> None:
    # Mirrors real production shape: every approved task materializes at least
    # one subtask, and the parent flips to IN_PROGRESS/IMPLEMENTING immediately
    # at approval time — so the gate that matters lives on subtask eligibility,
    # not on the (always-has-children) root branch.
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        project = Project(name="CARLO", key="CAR", repository_path="/tmp/unused")
        first_root = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="First goal",
            goal="First goal",
            status=TaskStatus.FAILED,
            stage=TaskStage.BLOCKED,
        )
        first_subtask = Task(
            id="CAR-2",
            project=project,
            sequence=2,
            parent_task_id="CAR-1",
            subtask_position=0,
            title="First goal step",
            goal="First goal step",
            status=TaskStatus.FAILED,
            stage=TaskStage.BLOCKED,
        )
        second_root = Task(
            id="CAR-3",
            project=project,
            sequence=3,
            title="Second goal",
            goal="Second goal",
            status=TaskStatus.IN_PROGRESS,
            stage=TaskStage.IMPLEMENTING,
        )
        second_subtask = Task(
            id="CAR-4",
            project=project,
            sequence=4,
            parent_task_id="CAR-3",
            subtask_position=0,
            title="Second goal step",
            goal="Second goal step",
            status=TaskStatus.READY,
            stage=TaskStage.QUEUED,
        )
        session.add_all([project, first_root, first_subtask, second_root, second_subtask])
        await session.commit()

    async def unused_runner(task_id: str) -> str:
        raise AssertionError(task_id)

    orchestrator = Orchestrator(engine, factory, unused_runner)
    assert await orchestrator._claim_next() is None

    async with factory() as session:
        first_root_task = await session.get(Task, "CAR-1")
        first_subtask_task = await session.get(Task, "CAR-2")
        first_root_task.status, first_root_task.stage = TaskStatus.DONE, TaskStage.COMPLETE
        first_subtask_task.status, first_subtask_task.stage = TaskStatus.DONE, TaskStage.COMPLETE
        await session.commit()

    assert await orchestrator._claim_next() == "CAR-4"
    await engine.dispose()


@pytest.mark.asyncio
async def test_root_task_serialization_does_not_cross_projects() -> None:
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        blocked_project = Project(name="Blocked", key="BLK", repository_path="/tmp/unused1")
        other_project = Project(name="Other", key="OTH", repository_path="/tmp/unused2")
        failed = Task(
            id="BLK-1",
            project=blocked_project,
            sequence=1,
            title="Failed",
            goal="Failed",
            status=TaskStatus.FAILED,
            stage=TaskStage.BLOCKED,
        )
        other = Task(
            id="OTH-1",
            project=other_project,
            sequence=1,
            title="Other",
            goal="Other",
            status=TaskStatus.READY,
            stage=TaskStage.QUEUED,
        )
        session.add_all([blocked_project, other_project, failed, other])
        await session.commit()

    async def unused_runner(task_id: str) -> str:
        raise AssertionError(task_id)

    assert await Orchestrator(engine, factory, unused_runner)._claim_next() == "OTH-1"
    await engine.dispose()


@pytest.mark.asyncio
async def test_explicit_depends_on_blocks_until_the_dependency_is_done() -> None:
    engine, factory = await empty_orchestration_store()
    async with factory() as session:
        upstream_project = Project(name="Upstream", key="UPS", repository_path="/tmp/unused1")
        downstream_project = Project(name="Downstream", key="DWN", repository_path="/tmp/unused2")
        dependency = Task(
            id="UPS-1",
            project=upstream_project,
            sequence=1,
            title="Dependency",
            goal="Dependency",
            status=TaskStatus.READY,
            stage=TaskStage.QUEUED,
        )
        dependent = Task(
            id="DWN-1",
            project=downstream_project,
            sequence=1,
            title="Dependent",
            goal="Dependent",
            status=TaskStatus.READY,
            stage=TaskStage.QUEUED,
            depends_on_task_ids=["UPS-1"],
        )
        session.add_all([upstream_project, downstream_project, dependency, dependent])
        await session.commit()

    async with factory() as session:
        dependent_task = await session.get(Task, "DWN-1")
        assert await Orchestrator._eligible(session, dependent_task) is False

        dependency_task = await session.get(Task, "UPS-1")
        dependency_task.status, dependency_task.stage = TaskStatus.DONE, TaskStage.COMPLETE
        await session.commit()

        dependent_task = await session.get(Task, "DWN-1")
        assert await Orchestrator._eligible(session, dependent_task) is True
    await engine.dispose()
