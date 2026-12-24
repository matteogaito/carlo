import json

import pytest

from carlo.planning import Planner, PlanningError, PlanningQuestion, PlanningRequest
from carlo.models import Project
from tests.fakes import FakeProvider, delivery_contract


@pytest.mark.asyncio
async def test_planner_uses_same_contract_for_task_and_discovery():
    from carlo.api import PlanPayload

    valid = PlanPayload.model_validate({
        "brief_markdown": "Brief", "plan_markdown": "Plan",
        "metadata": {
            "delivery": delivery_contract("pytest -q"),
            "skills": [], "validation_commands": ["pytest -q"],
            "browser_validation": False, "build_required": False,
            "run_required": False, "deployment_expected": False,
            "risk_flags": [], "affected_areas": [],
                "implementation_tasks": [{
                    "id": "one", "title": "One", "position": 0, "objective": "Deliver one",
                    "interfaces": ["existing API"], "constraints": [],
                    "done_when": ["works"],
            }],
        },
    })
    project = Project(name="Test", key="TEST", repository_path="/tmp", policies={})
    provider = FakeProvider(valid.model_dump_json())
    planner = Planner(provider, profile=None)
    direct = await planner.plan(PlanningRequest(project, "One", "Deliver one", "task-plan"))
    discovery = await planner.plan(PlanningRequest(project, "One", "Deliver one", "discovery-plan", handoff="Decision: use API"))
    assert direct == discovery == valid
    assert all("Inspect the repository" in call[1] for call in provider.calls)
    assert all("Awesome DESIGN.md" in call[1] for call in provider.calls)
    assert "Decision: use API" in provider.calls[1][1]

    provider.output = json.dumps({"question": "Which format?"})
    assert await planner.plan(PlanningRequest(project, "One", "Deliver one", "question")) == PlanningQuestion("Which format?")

    missing_final = valid.model_dump()
    missing_final["metadata"]["validation_commands"] = []
    provider.output = json.dumps(missing_final)
    with pytest.raises(PlanningError, match="final integration validation"):
        await planner.plan(PlanningRequest(project, "One", "Deliver one", "untested"))

    missing_delivery = valid.model_dump()
    missing_delivery["metadata"].pop("delivery")
    question = "Nessun Markdown descrive la consegna: vuoi ricevere uno ZIP o il checkout validato?"
    provider.outputs = [json.dumps(missing_delivery), json.dumps({"question": question})]
    result = await planner.plan(PlanningRequest(project, "One", "Deliver one", "delivery-missing"))
    assert result == PlanningQuestion(question)
    assert "metadata.delivery is required" in provider.calls[-1][1]


@pytest.mark.asyncio
async def test_planner_starts_a_fresh_session_for_each_attempt_and_later_retry():
    project = Project(name="Test", key="TEST", repository_path="/tmp", policies={})
    provider = FakeProvider(json.dumps({"question": "Which format?"}))
    provider.outputs = ["The previous plan was invalid.", provider.output]
    planner = Planner(provider, None)
    request = PlanningRequest(project, "One", "Deliver one", "task-plan")

    assert await planner.plan(request) == PlanningQuestion("Which format?")
    assert await planner.plan(request) == PlanningQuestion("Which format?")

    session_ids = [call[3] for call in provider.calls]
    assert len(session_ids) == len(set(session_ids)) == 3
    assert all(session_id.startswith("task-plan-") for session_id in session_ids)
    assert "previous plan is invalid" in provider.calls[1][1]


@pytest.mark.asyncio
async def test_technical_planner_uses_current_checkout_and_requires_a_complete_package(tmp_path):
    from carlo.api import PlanPayload

    project = Project(name="Test", key="TEST", repository_path="/old/repo", policies={})
    technical = PlanPayload.model_validate({
        "brief_markdown": "Shared feature brief", "plan_markdown": "Edit the importer and test it.",
        "metadata": {
            "skills": [], "validation_commands": [],
            "browser_validation": False, "build_required": False,
            "run_required": False, "deployment_expected": False,
            "risk_flags": [], "affected_areas": [],
            "implementation_tasks": [{
                "id": "feature-1", "title": "Import by date", "position": 0,
                "objective": "Imported photos appear under their metadata date.",
                "files": [{"path": "importer.py", "mode": "edit", "reason": "owns import"}],
                "interfaces": ["import_photo returns the destination path"],
                "changes": {"importer.py": "Use metadata date"},
                "constraints": [],
                "verification": {"commands": ["pytest -q tests/test_importer.py"], "success": "passes"},
                "done_when": ["Date and collision tests pass"],
            }],
        },
    })
    provider = FakeProvider(technical.model_dump_json())
    result = await Planner(provider, None).plan(PlanningRequest(
        project, "Import by date", "Place by metadata date", "technical-1",
        handoff="Parent brief and verified predecessor contract", technical_plan=True,
        repository_path=str(tmp_path),
    ))
    assert result == technical
    assert provider.calls[0][2] == str(tmp_path)
    assert "Parent brief and verified predecessor contract" in provider.calls[0][1]
    assert "Awesome DESIGN.md" not in provider.calls[0][1]


@pytest.mark.asyncio
async def test_feature_planner_rejects_premature_file_scoped_children():
    project = Project(name="Test", key="TEST", repository_path="/tmp", policies={}, validation_commands=["pytest -q"])
    output = {
        "brief_markdown": "Brief", "plan_markdown": "Plan",
        "metadata": {
            "skills": [], "validation_commands": ["pytest -q"],
            "browser_validation": False, "build_required": False,
            "run_required": False, "deployment_expected": False,
            "risk_flags": [], "affected_areas": [],
            "implementation_tasks": [{
                "id": "one", "title": "One", "position": 0, "objective": "Deliver one",
                "files": [{"path": "a.py", "mode": "edit", "reason": "implementation"}],
                "interfaces": ["existing API"], "changes": {"a.py": "Implement"},
                "constraints": [], "verification": {"commands": ["pytest -q"], "success": "passes"},
                "done_when": ["works"],
            }],
        },
    }
    provider = FakeProvider(json.dumps(output))
    with pytest.raises(PlanningError, match="feature-level"):
        await Planner(provider, None).plan(PlanningRequest(
            project, "One", "Deliver one", "feature-plan", handoff="Approved parent decision",
        ))
    assert len(provider.calls) == 3
    assert all("Approved parent decision" in call[1] for call in provider.calls)


@pytest.mark.asyncio
async def test_parent_planner_receives_implementation_limits_even_when_resuming():
    project = Project(name="Test", key="TEST", repository_path="/tmp", policies={}, validation_commands=["pytest -q"])
    provider = FakeProvider(json.dumps({"question": "Which contract?"}))
    target = {"model": "qwen3-coder-next", "usable_input_tokens": 56000, "context_pack_budget_tokens": 32000}

    await Planner(provider, None).plan(PlanningRequest(
        project, "Import photos", "Import and browse photos", "parent-plan",
        instruction="Continue after user answer", implementation_target=target,
    ))

    prompt = provider.calls[0][1]
    assert "Continue after user answer" in prompt
    assert "qwen3-coder-next" in prompt
    assert "32000" in prompt
    assert "independently verifiable" in prompt
    assert "Split" in prompt
