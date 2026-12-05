from copy import deepcopy

import pytest
from fastapi import HTTPException

from carlo.api import approve_plan_revision, validate_task_proposal
from carlo.domain import TaskStage, TaskStatus
from carlo.models import PlanRevision, Task
from carlo.planning import proposal_source, require_delivery
from tests.fakes import delivery_contract
from tests.test_discovery_api import feature_task, full_metadata, reviewed_state


@pytest.mark.parametrize("bad_delivery", [
    None,
    {**delivery_contract("make package"), "evidence": []},
    {**delivery_contract("make package"), "outputs": [" "]},
    {**delivery_contract("make package"), "commands": []},
    delivery_contract("unapproved command"),
])
@pytest.mark.asyncio
async def test_unknown_or_unverifiable_delivery_blocks_both_entry_routes(bad_delivery):
    metadata = full_metadata([feature_task("Implement", 0)])
    metadata.update(delivery=bad_delivery, validation_commands=["make package"])
    with pytest.raises(ValueError):
        require_delivery(metadata)

    proposal = {
        "id": "feature", "title": "Feature", "megaprompt": "Implement feature",
        "plan_draft": {"brief_markdown": "Brief", "plan_markdown": "Plan", "metadata": metadata},
    }
    state = {"task_proposals": [proposal]}
    proposal["draft_source"] = proposal_source(proposal, state)
    plan, error = validate_task_proposal(proposal, state)
    assert plan is None and "delivery" in error

    task = Task(id="APP-1", title="Feature", goal="Deliver", parent_task_id=None,
                status=TaskStatus.NOT_READY, stage=TaskStage.AWAITING_APPROVAL, version=1)
    revision = PlanRevision(revision=1, brief_markdown="Brief", plan_markdown="Plan", metadata_json=metadata)
    with pytest.raises(HTTPException) as error:
        await approve_plan_revision(object(), task, revision)
    assert error.value.status_code == 409
    assert task.status == TaskStatus.NOT_READY
    assert revision.approved_at is None


def test_delivery_can_come_from_any_markdown_or_explicit_discovery_decision():
    for evidence in (["docs/release/macos.md#testing"], ["User decision in Discovery: deliver a signed ZIP"]):
        metadata = full_metadata([feature_task("Implement", 0)])
        metadata["delivery"]["evidence"] = evidence
        metadata["delivery"]["outputs"] = ["dist/App.zip"]
        proposal = {"id": "feature", "title": "Feature", "megaprompt": "Implement",
                    "brief_markdown": "Brief", "plan_markdown": "Plan", "metadata": metadata}
        state = reviewed_state({"task_proposals": [deepcopy(proposal)]})
        plan, error = validate_task_proposal(state["task_proposals"][0], state)
        assert error is None
        assert plan.metadata.delivery.evidence == evidence
