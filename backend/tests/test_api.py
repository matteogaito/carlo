import asyncio
import json
import subprocess
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from carlo.admin import bootstrap_admin
from carlo.api import create_app
from carlo.config import Settings
from carlo.models import AgentProfile as AgentProfileRecord
from carlo.domain import TaskStage, TaskStatus
from carlo.models import Attempt, Base, Event, PlanRevision, Project, Task, ValidationRun
from carlo.provider import AgentProfile, AgentResult, ProviderError
from carlo.orchestrator import ImplementationPipeline, TaskStopRequested
from carlo.worker import _run_implementation_with_stop
from tests.fakes import FakeProvider, add_managed_profiles, delivery_contract


@pytest.mark.asyncio
async def test_health_checks_database_without_authentication() -> None:
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    app = create_app(factory, FakeProvider(""), Settings(app_origin="http://test"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

    @asynccontextmanager
    async def unavailable_database():
        raise SQLAlchemyError("connection details stay private")
        yield

    unavailable_app = create_app(unavailable_database, FakeProvider(""), Settings(app_origin="http://test"))
    async with AsyncClient(transport=ASGITransport(app=unavailable_app), base_url="http://test") as client:
        response = await client.get("/api/health")
    assert response.status_code == 503
    assert response.json() == {"detail": "database unavailable"}
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("accept", [True, False])
async def test_advisor_parent_amendment_needs_approval_before_revalidation(tmp_path: Path, accept: bool) -> None:
    from carlo.git import GitWorkspace
    from carlo.orchestrator import Orchestrator
    from tests.test_orchestration import empty_orchestration_store, repository_at
    from tests.test_work_package_escalation import package

    engine, factory = await empty_orchestration_store()
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE users RESTART IDENTITY CASCADE"))
    await bootstrap_admin(factory, "admin", "admin-password")
    repository = repository_at(tmp_path / "repo")
    workspace = GitWorkspace(repository, "carlo-Dev")
    checkout = await workspace.start("TST-1", "Parent")
    head = await workspace.checkpoint(checkout, "Prepared checkout")
    before, after = "test -f README.old.md", "test -f README.md"
    item = package()
    item["verification"]["commands"] = [before]
    async with factory() as session:
        await add_managed_profiles(session, "implementation", "advisor")
        project = Project(name="Test", key="TST", repository_path=str(repository))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Delivery",
                      status=TaskStatus.FAILED, stage=TaskStage.BLOCKED, approved_plan_revision=1)
        child = Task(id="TST-2", project=project, sequence=2, title="Finish", goal="Verify",
                     parent=parent, subtask_position=0, status=TaskStatus.FAILED, stage=TaskStage.BLOCKED,
                     approved_plan_revision=1, branch_name=checkout.branch,
                     worktree_path=str(checkout.path), checkpoint_sha=head)
        session.add_all([
            parent, child,
            Event(task=parent, type="git.task_started", payload={
                "checkpoint": head, "branch": checkout.branch, "path": str(checkout.path),
            }),
            PlanRevision(task=parent, revision=1, brief_markdown="Brief", plan_markdown="Parent plan",
                         metadata_json={"validation_commands": [before], "delivery": delivery_contract(before)},
                         approved_at=datetime.now(UTC)),
            PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Last slice",
                         metadata_json={"implementation_tasks": [item]}, approved_at=datetime.now(UTC)),
        ])
        await session.flush()
        attempt = Attempt(task_id=child.id, number=1, instruction="Original", outcome="validation_failed")
        session.add(attempt)
        await session.flush()
        session.add(ValidationRun(task_id=child.id, attempt_id=attempt.id, command=before, exit_code=1,
                                  classification="PARTIALLY_VERIFIED", summary="README moved"))
        await session.commit()

    class Advisor:
        async def run(self, profile, instruction, cwd, session_id, on_event=None):
            assert profile.name == "advisor"
            assert '"plan_task_id": "TST-1", "plan_revision": 1' in instruction
            return AgentResult(session_id, json.dumps({
                "action": "revise_parent_validation", "diagnosis": "README moved",
                "changes": [{"before": before, "after": after}],
            }), (), 0)

    provider = Advisor()
    orchestrator = Orchestrator(engine, factory, ImplementationPipeline(factory, provider, tmp_path / "artifacts").run)
    app = create_app(factory, provider, Settings(app_origin="http://test"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        assert (await client.post("/api/tasks/TST-2/retry")).status_code == 200
        assert await orchestrator.run_next() == "TST-2"
        assert await orchestrator.run_next() is None
        parent_view = (await client.get("/api/tasks/TST-1")).json()
        child_view = (await client.get("/api/tasks/TST-2")).json()
        assert parent_view["approved_plan_revision"] == 1
        assert parent_view["plan"]["revision"] == 1
        assert child_view["stage"] == "blocked"
        assert child_view["validation_amendment"] == parent_view["validation_amendment"]
        assert child_view["validation_amendment"]["changes"] == [{"before": before, "after": after}]
        assert (await client.post("/api/tasks/TST-2/retry")).status_code == 409
        decision = {"revision": 2, "version": parent_view["version"], "accept": accept}
        assert (await client.post("/api/tasks/TST-1/approve", json=decision)).status_code == 200
        assert (await client.post("/api/tasks/TST-1/approve", json=decision)).status_code == 409
        reviewed = (await client.get("/api/tasks/TST-2")).json()["validation_amendment"]
        assert reviewed["status"] == ("approved" if accept else "rejected")
        assert reviewed["reason"] == "README moved"

    assert await orchestrator.run_next() == ("TST-2" if accept else None)
    async with factory() as session:
        parent = await session.get(Task, "TST-1")
        child = await session.get(Task, "TST-2")
        runs = list(await session.scalars(select(ValidationRun).order_by(ValidationRun.id)))
        assert child.checkpoint_sha == head
        assert parent.approved_plan_revision == (2 if accept else 1)
        assert child.approved_plan_revision == 1
        assert child.status == (TaskStatus.DONE if accept else TaskStatus.FAILED)
        assert [run.command for run in runs] == ([before, after] if accept else [before])
    await engine.dispose()


@pytest.mark.asyncio
async def test_validation_logs_require_login_match_task_and_stay_inside_artifact_root(tmp_path: Path) -> None:
    from tests.test_orchestration import empty_orchestration_store

    engine, factory = await empty_orchestration_store()
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE users RESTART IDENTITY CASCADE"))
    await bootstrap_admin(factory, "admin", "admin-password")
    root = tmp_path / "artifacts"
    root.mkdir()
    log = root / "validation.log"
    log.write_text("full output: 7 skipped")
    report_directory = log.with_suffix(".report")
    report_directory.mkdir()
    (report_directory / "junit.xml").write_text(
        '<testsuite><testcase classname="jobs" name="test_retry" time="0.5">'
        '<failure message="Retry duplicated"/></testcase><testcase name="test_ack"/></testsuite>'
    )
    png = b"\x89PNG\r\n\x1a\n" + b"test image"
    (report_directory / "01 Before retry.png").write_bytes(png)
    (report_directory / "wrong.png").write_text("<html>not an image</html>")
    (root / "private.png").write_bytes(png)
    (report_directory / "linked.png").symlink_to(root / "private.png")
    project_report = tmp_path / ".artifacts" / "xcode" / "report"
    project_report.mkdir(parents=True)
    started = datetime.now(UTC)
    (project_report / "ios-e2e.xml").write_text('<testsuite><testcase name="test_relaunch"/></testsuite>')
    (project_report / "02 After relaunch.png").write_bytes(png + b"project report")
    finished = datetime.now(UTC)
    outside = tmp_path / "private.log"
    outside.write_text("must not leak")
    link = root / "linked.log"
    link.symlink_to(outside)
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        first = Task(id="TST-1", project=project, sequence=1, title="First", goal="Test")
        second = Task(id="TST-2", project=project, sequence=2, title="Second", goal="Test")
        session.add_all([first, second])
        await session.flush()
        runs = [ValidationRun(task_id=first.id, command="test", classification="TESTS_SKIPPED", summary="7 skipped", artifact_path=str(path)) for path in (log, outside, link)]
        runs[0].command = "pytest --junitxml .artifacts/xcode/report/ios-e2e.xml"
        runs[0].exit_code = 1
        runs[0].created_at, runs[0].updated_at = started, finished
        session.add_all(runs)
        await session.commit()
    app = create_app(factory, FakeProvider(""), Settings(app_origin="http://test", artifact_root=str(root)))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        route = f"/api/tasks/TST-1/validations/{runs[0].id}/log"
        report_route = route.removesuffix("/log") + "/report"
        assert (await client.get(route)).status_code == 401
        assert (await client.get(report_route)).status_code == 401
        screenshot_route = report_route + "/screenshots/"
        assert (await client.get(screenshot_route + "01%20Before%20retry.png")).status_code == 401
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        response = await client.get(route + "?tail=7")
        assert response.status_code == 200
        assert response.json()["content"] == "skipped"
        assert (await client.get(route + "?tail=999999")).status_code == 422
        assert (await client.get(f"/api/tasks/TST-2/validations/{runs[0].id}/log")).status_code == 404
        assert (await client.get(report_route.replace("TST-1", "TST-2"))).status_code == 404
        response = await client.get(report_route)
        assert response.json() == {
            "cases": [
                {"name": "jobs.test_retry", "status": "failure", "duration": "0.5", "detail": "Retry duplicated"},
                {"name": "test_ack", "status": "passed", "duration": None, "detail": ""},
                {"name": "test_relaunch", "status": "passed", "duration": None, "detail": ""},
            ],
            "screenshots": [
                {"file": "01 Before retry.png", "name": "01 Before retry", "test": None},
                {"file": "project/02 After relaunch.png", "name": "02 After relaunch", "test": None},
            ],
            "errors": [],
        }
        response = await client.get(screenshot_route + "01%20Before%20retry.png")
        assert response.headers["content-type"] == "image/png"
        assert response.content == png
        response = await client.get(screenshot_route + "project/02%20After%20relaunch.png")
        assert response.headers["content-type"] == "image/png"
        assert response.content == png + b"project report"
        for name in ("linked.png", "wrong.png", "%2e%2e/private.png"):
            assert (await client.get(screenshot_route + name)).status_code == 404
        for run in runs[1:]:
            assert (await client.get(f"/api/tasks/TST-1/validations/{run.id}/log")).status_code == 404
    await engine.dispose()


def planning_output(
    plan: str = "# Plan\nRun the existing tests.",
    implementation_tasks: list[dict[str, object]] | None = None,
) -> str:
    return json.dumps(
        {
            "brief_markdown": "# Brief\nEvidence: README.md",
            "plan_markdown": plan,
            "metadata": {
                "delivery": delivery_contract("pytest -q"),
                "skills": ["testing"],
                "implementation_tasks": implementation_tasks if implementation_tasks is not None else [
                    feature_task("Implement task", "Complete the approved goal.")
                ],
                "validation_commands": ["pytest -q"],
                "browser_validation": False,
                "build_required": False,
                "run_required": False,
                "deployment_expected": False,
                "risk_flags": [],
                "affected_areas": ["backend"],
            },
        }
    )


def work_package(title: str, objective: str, position: int = 0) -> dict[str, object]:
    return {
        "id": f"wp-{position + 1}", "title": title, "position": position,
        "objective": objective,
        "files": [{"path": "backend/carlo/api.py", "mode": "edit", "reason": "API entry point"}],
        "interfaces": ["Preserve the existing API response contract."],
        "changes": {"backend/carlo/api.py": objective},
        "constraints": [],
        "verification": {"commands": ["pytest -q tests/test_api.py --tb=short"], "success": "Tests pass."},
        "done_when": ["The endpoint behavior is covered by tests."],
        "budget": {"max_tool_calls": 20},
    }


def feature_task(title: str, objective: str, position: int = 0) -> dict[str, object]:
    return {
        "id": f"feature-{position + 1}", "title": title, "position": position,
        "objective": objective, "interfaces": ["Preserve the existing API contract."],
        "constraints": [], "done_when": ["Relevant tests pass."],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,pending_revision", [
    (TaskStage.IMPLEMENTING, False),
    (TaskStage.PREPARING_GIT, False),
    (TaskStage.BLOCKED, True),
])
async def test_technical_replan_stops_active_child_and_queues_fresh_planning(
    tmp_path: Path, stage: TaskStage, pending_revision: bool,
) -> None:
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(text(
            "TRUNCATE notification_deliveries, notification_cursors, login_failures, "
            "user_sessions, project_memberships, users, events, validation_runs, "
            "escalations, attempts, plan_revisions, tasks, projects, agent_profiles "
            "RESTART IDENTITY CASCADE"
        ))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build",
                      status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Implement",
                     parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS,
                     stage=stage, approved_plan_revision=2)
        feature = feature_task("Implement", "Complete feature")
        package = work_package("Code", "Write feature")
        session.add_all([project, parent, child,
            PlanRevision(task=child, revision=1, brief_markdown="Brief", plan_markdown="Feature",
                         metadata_json={"implementation_tasks": [feature]}, approved_at=datetime.now(UTC)),
            PlanRevision(task=child, revision=2, brief_markdown="Brief", plan_markdown="Technical",
                         metadata_json={"implementation_tasks": [package], "technical_packages": [package], "technical_package_index": 0},
                         approved_at=datetime.now(UTC)),
        ])
        await session.commit()
        if pending_revision:
            session.add(PlanRevision(task=child, revision=3, brief_markdown="Brief", plan_markdown="Pending correction",
                         metadata_json={"implementation_tasks": [package], "technical_packages": [package], "technical_package_index": 0}))
        session.add(Attempt(task_id=child.id, number=1, instruction="Implement", outcome=None))
        await session.commit()
    app = create_app(factory, FakeProvider(""), Settings(app_origin="http://test"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        before = await client.get("/api/tasks/TST-2")
        assert before.status_code == 200
        assert before.json()["technical_replan_allowed"] is True
        if pending_revision:
            assert before.json()["plan"]["revision"] == 3
        assert (await client.post("/api/tasks/TST-1/replan-technical")).status_code == 409
        url = "/api/tasks/TST-2/replan-technical"
        note = "Split the remaining work.\nRun the retry test first."
        if pending_revision:
            assert (await client.post(url, json={"note": "x" * 4001})).status_code == 422
            response = await client.post(url, json={"note": f"  {note}\n"})
        else:
            response = await client.post(url)
        assert response.status_code == 200
        assert (response.json()["status"], response.json()["stage"], response.json()["approved_plan_revision"]) == (
            "READY", "queued", 1,
        )
        assert response.json()["technical_replan_allowed"] is False
        assert (await client.post("/api/tasks/TST-2/replan-technical")).status_code == 409
    async with factory() as session:
        child = await session.get(Task, "TST-2")
        attempt = await session.scalar(select(Attempt).where(Attempt.task_id == "TST-2"))
        event = await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "task.technical_replan.requested"))
        assert child is not None and child.status == TaskStatus.READY
        assert attempt is not None and attempt.outcome == "interrupted"
        assert event is not None and event.payload["previous_revision"] == 2
        assert event.payload["superseded_revisions"] == ([3] if pending_revision else [])
        assert event.payload.get("note") == (note if pending_revision else None)
    await engine.dispose()


@pytest.mark.asyncio
async def test_answer_to_technical_planner_requeues_the_blocked_child(tmp_path: Path) -> None:
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(text(
            "TRUNCATE notification_deliveries, notification_cursors, login_failures, "
            "user_sessions, project_memberships, users, events, validation_runs, "
            "escalations, attempts, plan_revisions, tasks, projects, agent_profiles "
            "RESTART IDENTITY CASCADE"
        ))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.BLOCKED)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Create output", parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS, stage=TaskStage.BLOCKED, approved_plan_revision=1, planning_question={"text": "Which format?"})
        session.add_all([project, parent, child])
        await session.commit()
    app = create_app(factory, FakeProvider(""), Settings(app_origin="http://test"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        response = await client.post("/api/tasks/TST-2/plan/answer", json={"answer": "UTF-8 text"})
        assert response.status_code == 200
    async with factory() as session:
        child = await session.get(Task, "TST-2")
        parent = await session.get(Task, "TST-1")
        assert (child.status, child.stage, child.planning_question) == (TaskStatus.READY, TaskStage.QUEUED, None)
        assert (parent.status, parent.stage) == (TaskStatus.IN_PROGRESS, TaskStage.IMPLEMENTING)
        answer = await session.scalar(select(Event).where(Event.task_id == "TST-2", Event.type == "planning.technical.answer"))
        assert answer.payload == {"question": "Which format?", "answer": "UTF-8 text"}
    await engine.dispose()


@pytest.mark.asyncio
async def test_legacy_child_can_regenerate_without_touching_done_sibling(tmp_path: Path) -> None:
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(text(
            "TRUNCATE notification_deliveries, notification_cursors, login_failures, "
            "user_sessions, project_memberships, users, events, validation_runs, "
            "escalations, attempts, plan_revisions, tasks, projects, agent_profiles "
            "RESTART IDENTITY CASCADE"
        ))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    async with factory() as session:
        await add_managed_profiles(session, "plan", "technical-plan")
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build", status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        done = Task(id="TST-2", project=project, sequence=2, title="Done", goal="Done", parent=parent, subtask_position=0, status=TaskStatus.DONE, stage=TaskStage.COMPLETE)
        legacy = Task(id="TST-3", project=project, sequence=3, title="Legacy", goal="Finish parser", parent=parent, subtask_position=1, status=TaskStatus.FAILED, stage=TaskStage.BLOCKED, approved_plan_revision=1)
        session.add_all([project, parent, done, legacy, PlanRevision(task=legacy, revision=1, brief_markdown="Old brief", plan_markdown="Old plan", metadata_json={"implementation_tasks": [{"title": "Legacy", "prompt": "Finish parser"}]}, approved_at=datetime.now(UTC))])
        await session.commit()
    provider = FakeProvider(planning_output(implementation_tasks=[work_package("Finish parser", "Finish parser")]))
    app = create_app(factory, provider, Settings(app_origin="http://test"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        response = await client.post("/api/tasks/TST-3/regenerate-plan")
        assert response.status_code == 200
        data = response.json()
        assert data["plan"]["revision"] == 2
        assert data["plan"]["metadata"]["legacy_regeneration"] is True
        approved = await client.post("/api/tasks/TST-3/approve", json={"revision": 2, "version": data["version"]})
        assert approved.status_code == 200
    async with factory() as session:
        assert (await session.get(Task, "TST-2")).status == TaskStatus.DONE
        assert (await session.get(Task, "TST-3")).approved_plan_revision == 2
        assert len((await session.scalars(select(PlanRevision).where(PlanRevision.task_id == "TST-3"))).all()) == 2
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("with_note", [False, True])
async def test_parent_replan_uses_child_failure_evidence_without_changing_children(
    tmp_path: Path, with_note: bool,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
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
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    replacement_tasks = [
        feature_task(f"Replacement {number}", f"Implement replacement {number}", number - 1)
        for number in range(1, 4)
    ]
    provider = FakeProvider(
        planning_output("# Plan\nUse smaller tasks.", replacement_tasks)
    )
    async with factory() as session:
        await add_managed_profiles(session, "plan")
        project = Project(
            name="PhotoDigger",
            key="PHOTO",
            repository_path=str(repository),
            next_task_sequence=3,
        )
        parent = Task(
            id="PHOTO-1",
            project=project,
            sequence=1,
            title="PhotoDigger",
            goal="Build the app",
            status=TaskStatus.IN_PROGRESS,
            stage=TaskStage.IMPLEMENTING,
            approved_plan_revision=1,
        )
        child = Task(
            id="PHOTO-2",
            project=project,
            sequence=2,
            title="Oversized core",
            goal="Build project, UI, bookmarks, and operation models",
            status=TaskStatus.FAILED,
            stage=TaskStage.BLOCKED,
            parent=parent,
            subtask_position=0,
        )
        session.add_all([
            parent,
            child,
            PlanRevision(
                task=parent,
                revision=1,
                brief_markdown="# Brief",
                plan_markdown="# Current approved plan\nBuild one oversized core task.",
                metadata_json={},
                approved_at=datetime.now(UTC),
            ),
        ])
        await session.flush()
        session.add_all(
            [
                Attempt(
                    task_id=child.id,
                    number=1,
                    instruction="implement",
                    outcome="failed",
                ),
                ValidationRun(
                    task_id=child.id,
                    command="xcodebuild test",
                    exit_code=1,
                    classification="FAILED",
                    summary="2 failures",
                    failure_count=2,
                ),
                Event(
                    task=child,
                    type="execution.context_limit",
                    payload={"error": "Prompt too long"},
                ),
                Event(
                    task=child,
                    type="execution.session_metrics",
                    payload={"attempt": 1, "duration_seconds": 4.0, "model_calls": 2,
                             "tool_calls": 3, "outside_reads": ["README.md"],
                             "compactions": 1, "peak_prompt_tokens": 100,
                             "generated_tokens": 20, "outcome": "failed"},
                ),
            ]
        )
        await session.commit()

    app = create_app(factory, provider, Settings(app_origin="http://test"))
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        assert (await client.post("/api/tasks/PHOTO-2/replan")).status_code == 409
        for status, stage in (
            (TaskStatus.IN_PROGRESS, TaskStage.IMPLEMENTING),
            (TaskStatus.TEST, TaskStage.VALIDATING),
            (TaskStatus.DONE, TaskStage.COMPLETE),
        ):
            async with factory() as session:
                child = await session.get(Task, "PHOTO-2")
                child.status, child.stage = status, stage
                await session.commit()
            assert (await client.post("/api/tasks/PHOTO-1/replan")).status_code == 409
        async with factory() as session:
            child = await session.get(Task, "PHOTO-2")
            child.status, child.stage = TaskStatus.FAILED, TaskStage.BLOCKED
            parent = await session.get(Task, "PHOTO-1")
            parent.status, parent.stage = (
                TaskStatus.NOT_READY,
                TaskStage.AWAITING_APPROVAL,
            )
            session.add(
                PlanRevision(
                    task=parent,
                    revision=2,
                    brief_markdown="# Pending brief",
                    plan_markdown="# Pending plan",
                    metadata_json={},
                )
            )
            await session.commit()
        before = (await client.get("/api/tasks/PHOTO-1")).json()
        assert before["execution_summary"]["tool_calls"] == 3
        assert before["execution_summary"]["outside_reads"] == 1
        assert before["replan_allowed"] is True
        note = "Verifica prima la regressione del retry."
        if with_note:
            response = await client.post("/api/tasks/PHOTO-1/replan", json={"note": note})
        else:
            response = await client.post("/api/tasks/PHOTO-1/regenerate-plan")
        assert response.status_code == 200
        replanned = response.json()
        assert replanned["stage"] == "awaiting_approval"
        assert replanned["plan"]["revision"] == 3
        assert replanned["plan"]["metadata"]["replan"] is True

    instruction = provider.calls[0][1]
    assert "PHOTO-2" in instruction
    assert "Build one oversized core task." in instruction
    assert "Oversized core" in instruction
    assert "attempts: 1" in instruction
    assert "validation failures: 2" in instruction
    assert "context-limit events: 1" in instruction
    assert "fits one agent context" in instruction
    assert "Do not create validation-only tasks" in instruction
    assert (note in instruction) == with_note
    async with factory() as session:
        event = await session.scalar(select(Event).where(
            Event.task_id == "PHOTO-1", Event.type == "task.replan.started"
        ))
        assert event is not None and event.payload.get("note") == (note if with_note else None)
        child = await session.get(Task, "PHOTO-2")
        assert child.status == TaskStatus.FAILED
        assert child.superseded_at is None
        old_attempt_id = await session.scalar(
            select(Attempt.id).where(Attempt.task_id == child.id)
        )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        approved = await client.post(
            "/api/tasks/PHOTO-1/approve",
            json={
                "revision": replanned["plan"]["revision"],
                "version": replanned["version"],
            },
        )
        assert approved.status_code == 200
        assert approved.json()["subtask_count"] == 3

    async with factory() as session:
        old = await session.get(Task, "PHOTO-2")
        active = list(
            await session.scalars(
                select(Task)
                .where(
                    Task.parent_task_id == "PHOTO-1",
                    Task.superseded_at.is_(None),
                )
                .order_by(Task.subtask_position)
            )
        )
        assert old.superseded_at is not None
        assert [child.subtask_position for child in active] == [0, 1, 2]
        assert all(child.id != old.id for child in active)
        assert await session.get(Attempt, old_attempt_id)
        event = await session.scalar(
            select(Event).where(
                Event.task_id == "PHOTO-1", Event.type == "subtasks.replanned"
            )
        )
        assert event.payload["old_children"] == ["PHOTO-2"]
        assert event.payload["new_children"] == [child.id for child in active]
        aggregate = await session.get(Task, "PHOTO-1")
        aggregate.status, aggregate.stage = TaskStatus.READY, TaskStage.QUEUED
        await session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        assert (await client.post("/api/tasks/PHOTO-1/resume")).status_code == 200

    async with factory() as session:
        old = await session.get(Task, "PHOTO-2")
        child = old
        parent = Task(
            id="PHOTO-6",
            project_id=child.project_id,
            sequence=6,
            title="Second parent",
            goal="Restore after failure",
            status=TaskStatus.READY,
            stage=TaskStage.QUEUED,
        )
        session.add_all(
            [
                parent,
                Task(
                    id="PHOTO-7",
                    project_id=child.project_id,
                    sequence=7,
                    title="Queued child",
                    goal="Queued child",
                    status=TaskStatus.READY,
                    stage=TaskStage.QUEUED,
                    parent=parent,
                    subtask_position=0,
                ),
            ]
        )
        await session.commit()
    provider.output = planning_output("# Plan\nNo replacement tasks.", [])
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        assert (await client.post("/api/tasks/PHOTO-1/replan")).status_code == 502
    async with factory() as session:
        assert await session.scalar(
            select(func.count(Task.id)).where(
                Task.parent_task_id == "PHOTO-1", Task.superseded_at.is_(None)
            )
        ) == 3
    provider.output = "not JSON"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        assert (await client.post("/api/tasks/PHOTO-6/replan")).status_code == 502
    async with factory() as session:
        parent = await session.get(Task, "PHOTO-6")
        child = await session.get(Task, "PHOTO-7")
        assert (parent.status, parent.stage) == (TaskStatus.READY, TaskStage.QUEUED)
        assert child.superseded_at is None
        assert await session.scalar(
            select(func.count(Event.sequence)).where(
                Event.task_id == parent.id, Event.type == "task.replan.failed"
            )
        ) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_task_diagnostics_use_local_token_and_only_read_artifacts_in_root(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    attempt_log = artifact_root / "provider.json"
    attempt_log.write_text("attempt-output")
    outside_log = tmp_path / "outside.log"
    outside_log.write_text("must-not-leak")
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
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        project = Project(
            name="PhotoDigger",
            key="PHOTO",
            repository_path=str(tmp_path),
        )
        task = Task(
            id="PHOTO-12",
            project=project,
            sequence=12,
            title="Import photos",
            goal="Import photos",
        )
        session.add_all(
            [
                task,
                Event(task=task, type="execution.started", payload={}),
                Event(task=task, type="execution.failed", payload={"error": "boom"}),
            ]
        )
        await session.flush()
        session.add_all(
            [
                Attempt(
                    task_id=task.id,
                    number=1,
                    instruction="implement",
                    outcome="failed",
                    artifact_path=str(attempt_log),
                ),
                ValidationRun(
                    task_id=task.id,
                    command="make test",
                    classification="FAILED",
                    summary="failed",
                    artifact_path=str(outside_log),
                ),
            ]
        )
        await session.commit()
        first_sequence = await session.scalar(
            select(func.min(Event.sequence)).where(Event.task_id == task.id)
        )

    app = create_app(
        factory,
        FakeProvider("{}"),
        Settings(
            app_origin="http://test",
            artifact_root=str(artifact_root),
            diagnostics_token="diagnostic-secret",
        ),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (
            await client.get("/api/diagnostics/tasks/PHOTO-12/events")
        ).status_code == 401
        assert (
            await client.get(
                "/api/diagnostics/tasks/PHOTO-12/events",
                headers={"Authorization": "Bearer wrong"},
            )
        ).status_code == 401
        headers = {"Authorization": "Bearer diagnostic-secret"}
        events = (
            await client.get(
                f"/api/diagnostics/tasks/PHOTO-12/events?after={first_sequence}",
                headers=headers,
            )
        ).json()
        assert [event["type"] for event in events] == ["execution.failed"]
        logs = (
            await client.get(
                "/api/diagnostics/tasks/PHOTO-12/logs?tail=6", headers=headers
            )
        ).json()
        assert logs["attempts"][0]["content"] == "output"
        assert logs["validations"][0]["content"] is None

    async with AsyncClient(
        transport=ASGITransport(app=app, client=("192.0.2.1", 123)),
        base_url="http://test",
        headers={"Authorization": "Bearer diagnostic-secret"},
    ) as client:
        assert (
            await client.get("/api/diagnostics/tasks/PHOTO-12/events")
        ).status_code == 403
    await engine.dispose()


@pytest.mark.asyncio
async def test_task_stays_not_ready_until_plan_is_approved(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(
        ["git", "init", "-b", "carlo-Dev", str(repository)],
        check=True,
        capture_output=True,
    )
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
    provider = FakeProvider(
        json.dumps(
            {
                "brief_markdown": "# Brief\nEvidence: README.md",
                "plan_markdown": "# Plan\nRun the existing tests.",
                "metadata": {
                    "delivery": delivery_contract("pytest -q"),
                    "title": "Add authenticated login",
                    "description": "Reuse the existing API boundary and session storage.",
                    "key_points": ["Preserve the current error envelope"],
                    "implementation_tasks": [
                        {
                            "id": "login", "title": "Add the login endpoint", "position": 0,
                            "objective": "Implement login using the existing auth service.",
                            "interfaces": ["Preserve the API error envelope."],
                            "constraints": [],
                            "done_when": ["Login succeeds and invalid credentials are rejected by tests."],
                        }
                    ],
                    "skills": ["testing"],
                    "validation_commands": ["pytest -q"],
                    "browser_validation": False,
                    "build_required": False,
                    "run_required": False,
                    "deployment_expected": False,
                    "risk_flags": [],
                    "affected_areas": ["backend"],
                },
            }
        )
    )
    provider.outputs = [
        json.dumps({"question": "Use a compact or an airy login screen?"}),
        json.dumps({"question": "Which delivery target should be checked?"}),
        planning_output(implementation_tasks=[{"title": "Incomplete", "prompt": "Legacy handoff"}]),
        provider.output,
    ]
    provider.events = (
        {"type": "agent_start"},
        {
            "type": "tool_execution_start",
            "toolName": "read",
            "args": {"path": "README.md"},
        },
        {
            "type": "tool_execution_end",
            "toolName": "read",
            "isError": False,
            "result": "do not persist",
        },
        {"type": "message_update", "delta": "{"},
        {"type": "message_update", "delta": '"brief_markdown"'},
    )
    provider.used_skills = ("carlo-planning",)
    provider.resource_revisions = {
        "superpowers": "a" * 40,
        "frontend-design": "b" * 40,
    }
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    async with factory() as session:
        profile = (await add_managed_profiles(session, "plan", "technical-plan"))["plan"]
        profile.effort = "high"
        profile.permissions = {"tools": ["read", "grep", "find", "ls", "bash"]}
        profile.default_skills = ["carlo-planning", "carlo-ui-design"]
        await session.commit()
    app = create_app(factory, provider, Settings(app_origin="http://test"))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        assert login.status_code == 200
        client.headers["Origin"] = "http://test"
        project_response = await client.post(
            "/api/projects",
            json={"name": "CARLO", "key": "CAR", "repository_path": str(repository)},
        )
        assert project_response.status_code == 201
        task_response = await client.post(
            "/api/tasks",
            json={
                "project_id": project_response.json()["id"],
                "title": "Login",
                "goal": "Add login",
            },
        )
        assert task_response.status_code == 201
        task = task_response.json()
        assert task["id"] == "CAR-1"
        assert task["status"] == "NOT_READY"
        assert task["updated_at"]
        assert task["prompt_path"].endswith("-CAR-1-login.md")
        prompt = repository / task["prompt_path"]
        assert prompt.parent == repository / ".carlo" / "prompts"
        assert prompt.read_text() == "Add login"

        plan_response = await client.post(f'/api/tasks/{task["id"]}/plan')
        assert plan_response.status_code == 200
        assert plan_response.json()["planning_question"]["text"] == "Use a compact or an airy login screen?"
        answer_path = f'/api/tasks/{task["id"]}/plan/answer'
        delivery_question = await client.post(answer_path, json={"answer": "Use the compact direction."})
        assert delivery_question.json()["planning_question"]["text"] == "Which delivery target should be checked?"
        plan_response = await client.post(answer_path, json={"answer": "Verify the checkout."})
        assert plan_response.status_code == 200
        assert len(provider.calls) == 4
        final_instruction = provider.calls[-1][1]
        assert "implementation_tasks" in final_instruction
        assert "Add login" in final_instruction
        assert "Use the compact direction." in final_instruction
        assert "Verify the checkout." in final_instruction
        assert plan_response.json()["used_skills"] == ["carlo-planning"]
        planned = (await client.get(f'/api/tasks/{task["id"]}')).json()
        assert planned["stage"] == "awaiting_approval"
        assert planned["plan"]["metadata"]["validation_commands"] == ["pytest -q"]
        assert planned["plan"]["metadata"]["title"] == "Add authenticated login"
        assert planned["plan"]["metadata"]["implementation_tasks"][0]["title"] == "Add the login endpoint"
        assert planned["used_skills"] == ["carlo-planning"]
        assert planned["skill_revisions"] == {
            name: [revision]
            for name, revision in provider.resource_revisions.items()
        }
        assert planned["plan"]["metadata"]["planner_profile"] == {
            "name": "plan",
            "provider": "pi",
            "model": "test-model",
            "effort": "high",
            "tools": ["read", "grep", "find", "ls", "bash"],
        }
        activity = [event for event in planned["events"] if event["type"].startswith("planning.")]
        assert sum(event["type"] == "planning.drafting" for event in activity) == 3
        assert any(
            event["type"] == "planning.tool.started"
            and event["payload"] == {"tool": "read", "detail": "README.md"}
            for event in activity
        )
        assert any(event["type"] == "planning.skills_used" for event in activity)
        assert "do not persist" not in json.dumps(activity)

        approved = await client.post(
            f'/api/tasks/{task["id"]}/approve', json={"revision": 1, "version": planned["version"]}
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "IN_PROGRESS"
        listed = (await client.get("/api/tasks")).json()
        child = next(item for item in listed if item["parent_task_id"] == task["id"])
        assert (child["title"], child["status"], child["stage"]) == (
            "Add the login endpoint",
            "READY",
            "queued",
        )
        assert child["parent_title"] == "Login"
        child_detail = (await client.get(f'/api/tasks/{child["id"]}')).json()
        assert "files" not in child_detail["plan"]["metadata"]["implementation_tasks"][0]

        async with factory() as session:
            parent_record = await session.get(Task, task["id"])
            child_record = await session.get(Task, child["id"])
            assert parent_record is not None and child_record is not None
            parent_record.status, parent_record.stage = TaskStatus.READY, TaskStage.QUEUED
            child_record.status, child_record.stage = TaskStatus.READY, TaskStage.IMPLEMENTING
            await session.commit()

        resumed = await client.post(f'/api/tasks/{task["id"]}/resume')
        assert resumed.status_code == 200
        assert (resumed.json()["status"], resumed.json()["stage"]) == (
            "IN_PROGRESS",
            "implementing",
        )
        async with factory() as session:
            resumed_child = await session.get(Task, child["id"])
            assert resumed_child is not None
            assert (resumed_child.status, resumed_child.stage) == (
                TaskStatus.READY,
                TaskStage.QUEUED,
            )

        async with factory() as session:
            session.add(
                ValidationRun(
                    task_id=task["id"],
                    command="pytest -q",
                    exit_code=1,
                    classification="PARTIALLY_VERIFIED",
                    summary="2 failed",
                    failure_count=2,
                )
            )
            await session.commit()
        detail = (await client.get(f'/api/tasks/{task["id"]}')).json()
        assert detail["validations"][0]["failure_count"] == 2
        assert any(event["type"] == "plan.approved" for event in detail["events"])

        profiles = (await client.get("/api/agent-profiles")).json()
        assert any(profile["name"] == "plan" for profile in profiles)
        assert any(profile["name"] == "technical-plan" for profile in profiles)
        technical = await client.patch(
            "/api/agent-profiles/technical-plan",
            json={"effort": "low"},
        )
        assert technical.status_code == 200
        assert technical.json()["effort"] == "low"
        updated = await client.patch(
            "/api/agent-profiles/plan",
            json={"effort": "high"},
        )
        assert updated.status_code == 200
        assert updated.json()["effort"] == "high"
        invalid_effort = await client.patch(
            "/api/agent-profiles/plan",
            json={"effort": "unlimited"},
        )
        assert invalid_effort.status_code == 422
        assert "model" not in updated.json()
        invalid_policy = await client.patch(
            "/api/agent-profiles/plan",
            json={"context_policy": {"context_window_percent": 0}},
        )
        assert invalid_policy.status_code == 422

    assert provider.calls[0][0].name == "plan"
    assert provider.calls[0][0].skills == (
        "carlo-runtime",
        "carlo-planning",
        "carlo-ui-design",
    )
    assert provider.calls[0][1].startswith("/skill:carlo-planning ")
    assert provider.calls[0][2] == str(repository)
    await engine.dispose()


@pytest.mark.asyncio
async def test_failed_task_rework_replans_original_goal_and_preserves_history(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(
        ["git", "init", "-b", "carlo-Dev", str(repository)],
        check=True,
        capture_output=True,
    )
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
    provider = FakeProvider(planning_output("# Plan\nFresh implementation."))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    async with factory() as session:
        await add_managed_profiles(session, "plan")
        await session.commit()
    app = create_app(factory, provider, Settings(app_origin="http://test"))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        project = (
            await client.post(
                "/api/projects",
                json={
                    "name": "CARLO",
                    "key": "CAR",
                    "repository_path": str(repository),
                },
            )
        ).json()
        task = (
            await client.post(
                "/api/tasks",
                json={
                    "project_id": project["id"],
                    "title": "Login",
                    "goal": "Add login from the original request",
                },
            )
        ).json()
        planned = (await client.post(f'/api/tasks/{task["id"]}/plan')).json()
        await client.post(
            f'/api/tasks/{task["id"]}/approve',
            json={"revision": 1, "version": planned["version"]},
        )

        async with factory() as session:
            failed = await session.get(Task, task["id"])
            assert failed is not None
            failed.status = TaskStatus.FAILED
            failed.stage = TaskStage.BLOCKED
            failed.branch_name = "CAR-1-login"
            failed.worktree_path = "/tmp/CAR-1-login"
            failed.checkpoint_sha = "abc1234"
            session.add(
                Event(task=failed, type="execution.failed", payload={"outcome": "failed"})
            )
            await session.commit()

        response = await client.post(f'/api/tasks/{task["id"]}/rework')

        assert response.status_code == 200
        reworked = response.json()
        assert reworked["status"] == "NOT_READY"
        assert reworked["stage"] == "awaiting_approval"
        assert reworked["approved_plan_revision"] is None
        assert reworked["plan"]["revision"] == 2
        assert reworked["branch_name"] is None
        assert reworked["worktree_path"] is None
        assert reworked["checkpoint_sha"] is None
        detail = (await client.get(f'/api/tasks/{task["id"]}')).json()
        assert any(event["type"] == "execution.failed" for event in detail["events"])
        started = next(
            event for event in detail["events"] if event["type"] == "task.rework.started"
        )
        assert started["payload"]["previous_branch"] == "CAR-1-login"
        historical = await client.post(
            f'/api/tasks/{task["id"]}/approve',
            json={"revision": 1, "version": reworked["version"]},
        )
        assert historical.status_code == 409

        async with factory() as session:
            revisions = (
                await session.scalars(
                    select(PlanRevision)
                    .where(PlanRevision.task_id == task["id"])
                    .order_by(PlanRevision.revision)
                )
            ).all()
            assert [revision.revision for revision in revisions] == [1, 2]

    assert "Add login from the original request" in provider.calls[1][1]
    assert "fresh rework" in provider.calls[1][1].lower()
    await engine.dispose()


@pytest.mark.asyncio
async def test_stop_and_resume_pause_parent_and_child_together(tmp_path: Path) -> None:
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(text(
            "TRUNCATE notification_deliveries, notification_cursors, login_failures, "
            "user_sessions, project_memberships, users, events, validation_runs, "
            "escalations, attempts, plan_revisions, tasks, projects, agent_profiles "
            "RESTART IDENTITY CASCADE"
        ))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    async with factory() as session:
        project = Project(name="Test", key="TST", repository_path=str(tmp_path))
        parent = Task(id="TST-1", project=project, sequence=1, title="Parent", goal="Build",
                      status=TaskStatus.IN_PROGRESS, stage=TaskStage.IMPLEMENTING)
        child = Task(id="TST-2", project=project, sequence=2, title="Child", goal="Build",
                     parent=parent, subtask_position=0, status=TaskStatus.IN_PROGRESS,
                     stage=TaskStage.IMPLEMENTING, approved_plan_revision=1)
        session.add_all([project, parent, child, PlanRevision(
            task=child, revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json={}
        )])
        await session.flush()
        session.add(Attempt(task_id=child.id, number=1, instruction="Running"))
        await session.commit()
    app = create_app(factory, FakeProvider(""), Settings(app_origin="http://test"))
    class RunningPi:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.killed = asyncio.Event()
            self.stopped_ids: tuple[str, ...] = ()

        async def stop_tasks(self, task_ids: tuple[str, ...]) -> None:
            self.stopped_ids = task_ids
            self.killed.set()

    running_pi = RunningPi()

    async def silent_runner(task_id: str) -> str:
        running_pi.started.set()
        await running_pi.killed.wait()
        raise ProviderError("Pi terminated")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        running = asyncio.create_task(_run_implementation_with_stop(
            factory, running_pi, silent_runner, "TST-2", poll_seconds=0.01
        ))
        await running_pi.started.wait()
        stopped = await client.post("/api/tasks/TST-2/stop")
        assert stopped.status_code == 200
        with pytest.raises(TaskStopRequested):
            await asyncio.wait_for(running, 1)
        assert set(running_pi.stopped_ids) == {"TST-1", "TST-2"}
        async with factory() as session:
            parent = await session.get(Task, "TST-1")
            child = await session.get(Task, "TST-2")
            attempt = await session.scalar(select(Attempt).where(Attempt.task_id == child.id))
            assert (parent.status, parent.stage) == (TaskStatus.READY, TaskStage.QUEUED)
            assert (child.status, child.stage) == (TaskStatus.READY, TaskStage.QUEUED)
            assert attempt.outcome == "interrupted"
            attempt_id = attempt.id
        with pytest.raises(TaskStopRequested):
            await ImplementationPipeline(factory, FakeProvider(""), tmp_path)._mark_attempt_outcome(
                "TST-2", attempt_id, "failed", "Pi terminated after stop"
            )
        async with factory() as session:
            assert (await session.get(Attempt, attempt_id)).outcome == "interrupted"
        resumed = await client.post("/api/tasks/TST-2/resume")
        assert (resumed.status_code, resumed.json()["stage"]) == (200, "queued")
        async with factory() as session:
            parent = await session.get(Task, "TST-1")
            child = await session.get(Task, "TST-2")
            assert (parent.status, parent.stage) == (TaskStatus.IN_PROGRESS, TaskStage.IMPLEMENTING)
            child.status, child.stage = TaskStatus.READY, TaskStage.IMPLEMENTING
            session.add(Attempt(task_id=child.id, number=2, instruction="Stale attempt"))
            await session.commit()
        recovered = await client.post("/api/tasks/TST-2/resume")
        assert (recovered.status_code, recovered.json()["stage"]) == (200, "queued")
        async with factory() as session:
            child = await session.get(Task, "TST-2")
            stale = await session.scalar(select(Attempt).where(
                Attempt.task_id == child.id, Attempt.number == 2
            ))
            assert stale.outcome == "interrupted"
            child.status, child.stage = TaskStatus.IN_PROGRESS, TaskStage.IMPLEMENTING
            await session.commit()
        stopped_parent = await client.post("/api/tasks/TST-1/stop")
        assert stopped_parent.status_code == 200
        async with factory() as session:
            parent = await session.get(Task, "TST-1")
            child = await session.get(Task, "TST-2")
            assert (parent.status, parent.stage) == (TaskStatus.READY, TaskStage.QUEUED)
            assert (child.status, child.stage) == (TaskStatus.READY, TaskStage.QUEUED)
    await engine.dispose()


@pytest.mark.asyncio
async def test_failed_subtask_retry_resets_legacy_checkout_without_planning(
    tmp_path: Path,
) -> None:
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
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    provider = FakeProvider(planning_output())
    app = create_app(factory, provider, Settings(app_origin="http://test"))
    async with factory() as session:
        profile = (await add_managed_profiles(session, "implementation"))["implementation"]
        project = Project(
            name="CARLO", key="CAR", repository_path=str(tmp_path / "repo")
        )
        parent = Task(
            id="CAR-1",
            project=project,
            sequence=1,
            title="Parent",
            goal="Parent",
            status=TaskStatus.FAILED,
            stage=TaskStage.BLOCKED,
        )
        child = Task(
            id="CAR-2",
            project=project,
            parent=parent,
            subtask_position=0,
            sequence=2,
            title="Child",
            goal="Finish only this child",
            status=TaskStatus.FAILED,
            stage=TaskStage.BLOCKED,
            approved_plan_revision=1,
            active_profile_id=profile.id,
            branch_name="CAR-2-child",
            worktree_path="/tmp/CAR-2-child",
            checkpoint_sha="abc1234",
        )
        plan = PlanRevision(
            task=child,
            revision=1,
            brief_markdown="Brief",
            plan_markdown="Existing plan",
            metadata_json={},
        )
        session.add_all([project, parent, child, plan])
        await session.flush()
        session.add(
            Attempt(
                task_id=child.id,
                number=4,
                profile_id=profile.id,
                instruction="Previous attempt",
                outcome="validation_failed",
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
        client.headers["Origin"] = "http://test"
        response = await client.post("/api/tasks/CAR-2/retry")
        async with factory() as session:
            failed_again = await session.get(Task, "CAR-2")
            assert failed_again is not None
            failed_again.status = TaskStatus.FAILED
            failed_again.stage = TaskStage.BLOCKED
            failed_again.branch_name = None
            failed_again.worktree_path = None
            failed_again.checkpoint_sha = None
            await session.commit()
        second_retry = await client.post("/api/tasks/CAR-2/retry")
        async with factory() as session:
            blocked = await session.get(Task, "CAR-2")
            assert blocked is not None
            blocked.status = TaskStatus.IN_PROGRESS
            blocked.stage = TaskStage.BLOCKED
            blocked.branch_name = "CAR-1_parent"
            blocked.worktree_path = str(tmp_path / "repo")
            await session.commit()
        blocked_retry = await client.post("/api/tasks/CAR-2/retry")
        async with factory() as session:
            blocked = await session.get(Task, "CAR-2")
            assert blocked is not None
            blocked.status = TaskStatus.FAILED
            blocked.stage = TaskStage.BLOCKED
            session.add(PlanRevision(
                task=blocked,
                revision=2,
                brief_markdown="Brief",
                plan_markdown="Needs approval",
                metadata_json={},
                approved_at=None,
            ))
            await session.commit()
        pending_retry = await client.post("/api/tasks/CAR-2/retry")

    assert response.status_code == 200
    retried = response.json()
    assert retried["status"] == "READY"
    assert retried["stage"] == "queued"
    assert retried["approved_plan_revision"] == 1
    assert retried["branch_name"] is None
    assert retried["worktree_path"] is None
    assert retried["checkpoint_sha"] is None
    assert second_retry.status_code == 200
    assert blocked_retry.status_code == 200
    assert blocked_retry.json()["branch_name"] == "CAR-1_parent"
    assert blocked_retry.json()["worktree_path"] == str(tmp_path / "repo")
    assert pending_retry.status_code == 409
    assert pending_retry.json()["detail"] == "plan revision 2 requires approval before retry"
    assert provider.calls == []
    async with factory() as session:
        parent = await session.get(Task, "CAR-1")
        event = await session.scalar(
            select(Event).where(
                Event.task_id == "CAR-2", Event.type == "task.retry.started"
            )
        )
        assert event is not None
        assert event.payload["previous_attempt"] == 4
        assert event.payload["fresh_checkout"] is True
        assert event.payload["previous_worktree"] == "/tmp/CAR-2-child"
        assert parent is not None
        assert (parent.status, parent.stage) == (
            TaskStatus.IN_PROGRESS,
            TaskStage.IMPLEMENTING,
        )
    await engine.dispose()


@pytest.mark.asyncio
async def test_failed_rework_planning_returns_task_to_retryable_failed_state(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(
        ["git", "init", "-b", "carlo-Dev", str(repository)],
        check=True,
        capture_output=True,
    )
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
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    async with factory() as session:
        await add_managed_profiles(session, "plan")
        project = Project(
            name="CARLO", key="CAR", repository_path=str(repository)
        )
        session.add(
            Task(
                id="CAR-1",
                project=project,
                sequence=1,
                title="Login",
                goal="Add login",
                status=TaskStatus.FAILED,
                stage=TaskStage.BLOCKED,
            )
        )
        await session.commit()
    class FailingProvider(FakeProvider):
        async def run(self, *args, **kwargs):
            raise ProviderError("400: function tools require /v1/responses")

    app = create_app(factory, FailingProvider(""), Settings(app_origin="http://test"))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        response = await client.post("/api/tasks/CAR-1/rework")
        assert response.status_code == 502
        assert response.json()["detail"] == "400: function tools require /v1/responses"
        task = (await client.get("/api/tasks/CAR-1")).json()
        assert task["status"] == "FAILED"
        assert task["stage"] == "blocked"
        assert any(
            event["type"] == "task.rework.planning_failed"
            for event in task["events"]
        )
        assert any(
            event["type"] == "planning.failed"
            and event["payload"]["error"]
            == "400: function tools require /v1/responses"
            for event in task["events"]
        )
    await engine.dispose()


@pytest.mark.asyncio
async def test_task_rejects_non_markdown_upload_without_creating_file(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(
        ["git", "init", "-b", "carlo-Dev", str(repository)],
        check=True,
        capture_output=True,
    )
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
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    app = create_app(factory, FakeProvider("{}"), Settings(app_origin="http://test"))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        client.headers["Origin"] = "http://test"
        project = (
            await client.post(
                "/api/projects",
                json={"name": "CARLO", "key": "CAR", "repository_path": str(repository)},
            )
        ).json()
        response = await client.post(
            "/api/tasks",
            json={
                "project_id": project["id"],
                "title": "Bad prompt",
                "goal": "content",
                "prompt_filename": "prompt.txt",
            },
        )

    assert response.status_code == 422
    assert not (repository / "prompts").exists()
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(Task)) == 0
    await engine.dispose()


@pytest.mark.asyncio
async def test_planning_runs_concurrently_without_the_implementation_lock(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(
        ["git", "init", "-b", "carlo-Dev", str(repository)],
        check=True,
        capture_output=True,
    )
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
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await add_managed_profiles(session, "plan")
        await session.commit()
    await bootstrap_admin(factory, "admin", "admin-password")

    output = planning_output()

    class ConcurrentProvider:
        def __init__(self) -> None:
            self.entered = 0
            self.both_entered = asyncio.Event()
            self.release = asyncio.Event()

        async def run(
            self,
            profile: AgentProfile,
            instruction: str,
            cwd: str,
            session_id: str,
            on_event=None,
        ) -> AgentResult:
            self.entered += 1
            if self.entered == 2:
                self.both_entered.set()
            await self.release.wait()
            return AgentResult(session_id, output, (), 0)

        async def stop(self, session_id: str) -> None:
            return None

        def status(self, session_id: str) -> str:
            return "idle"

    provider = ConcurrentProvider()
    app = create_app(factory, provider, Settings(app_origin="http://test"))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        assert login.status_code == 200
        client.headers["Origin"] = "http://test"
        project = (
            await client.post(
                "/api/projects",
                json={"name": "CARLO", "key": "CAR", "repository_path": str(repository)},
            )
        ).json()
        tasks = [
            (
                await client.post(
                    "/api/tasks",
                    json={"project_id": project["id"], "title": title, "goal": title},
                )
            ).json()
            for title in ("One", "Two")
        ]
        planning = [
            asyncio.create_task(client.post(f'/api/tasks/{task["id"]}/plan'))
            for task in tasks
        ]
        await asyncio.wait_for(provider.both_entered.wait(), 2)
        provider.release.set()
        responses = await asyncio.gather(*planning)
        assert [response.status_code for response in responses] == [200, 200]
    await engine.dispose()


@pytest.mark.asyncio
async def test_reorder_tasks_sets_priority_from_the_given_order(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    subprocess.run(["git", "init", "-b", "main", str(repository)], check=True, capture_output=True)
    engine = create_async_engine("postgresql+psycopg:///carlo_test")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(text("TRUNCATE projects, users, agent_profiles RESTART IDENTITY CASCADE"))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await bootstrap_admin(factory, "admin", "admin-password")
    app = create_app(factory, FakeProvider(json.dumps({})), Settings(app_origin="http://test"))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/api/auth/login", json={"username": "admin", "password": "admin-password"})
        client.headers["Origin"] = "http://test"
        project = (await client.post("/api/projects", json={"name": "CARLO", "key": "CAR", "repository_path": str(repository)})).json()

        async with factory() as session:
            project_record = await session.get(Project, project["id"])
            session.add_all([
                Task(id="CAR-1", project=project_record, sequence=1, title="One", goal="One", status=TaskStatus.NOT_READY, stage=TaskStage.CREATED),
                Task(id="CAR-2", project=project_record, sequence=2, title="Two", goal="Two", status=TaskStatus.NOT_READY, stage=TaskStage.CREATED),
                Task(id="CAR-3", project=project_record, sequence=3, title="Three", goal="Three", status=TaskStatus.NOT_READY, stage=TaskStage.CREATED),
            ])
            await session.commit()

        reordered = await client.post("/api/tasks/reorder", json={"task_ids": ["CAR-3", "CAR-1", "CAR-2"]})
        assert reordered.status_code == 200
        assert [task["priority"] for task in reordered.json()] == [3, 2, 1]

        listed = (await client.get("/api/tasks")).json()
        assert [task["id"] for task in listed] == ["CAR-3", "CAR-1", "CAR-2"]

        missing = await client.post("/api/tasks/reorder", json={"task_ids": ["CAR-1", "CAR-404"]})
        assert missing.status_code == 404

        finished_at = datetime(2026, 12, 1, tzinfo=UTC)
        async with factory() as session:
            for task_id in ("CAR-1", "CAR-2"):
                item = await session.get(Task, task_id)
                item.status, item.stage = TaskStatus.DONE, TaskStage.COMPLETE
            session.add(Event(task_id="CAR-1", type="execution.completed", created_at=finished_at))
            await session.commit()
        listed = {item["id"]: item for item in (await client.get("/api/tasks")).json()}
        assert datetime.fromisoformat(listed["CAR-1"]["completed_at"]) == finished_at
        assert listed["CAR-2"]["completed_at"] == listed["CAR-2"]["updated_at"]
        assert "completed_at" not in listed["CAR-3"]
    await engine.dispose()
