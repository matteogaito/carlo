from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import PlanRevision, Task
from .planning import require_delivery


AMENDMENT = "parent_validation_amendment"


async def final_parent_plan(
    session: AsyncSession, task: Task, plan: PlanRevision,
) -> PlanRevision | None:
    if not task.parent_task_id:
        return None
    packages = plan.metadata_json.get("technical_packages") or []
    if packages and plan.metadata_json.get("technical_package_index", 0) < len(packages) - 1:
        return None
    later = await session.scalar(select(Task.id).where(
        Task.parent_task_id == task.parent_task_id,
        Task.superseded_at.is_(None),
        Task.subtask_position > task.subtask_position,
    ).limit(1))
    if later:
        return None
    return await session.scalar(select(PlanRevision).join(Task, PlanRevision.task_id == Task.id).where(
        Task.id == task.parent_task_id, PlanRevision.revision == Task.approved_plan_revision,
    ))


async def pending_validation_amendment(
    session: AsyncSession, parent_id: str,
) -> PlanRevision | None:
    latest = await session.scalar(select(PlanRevision).where(
        PlanRevision.task_id == parent_id,
    ).order_by(PlanRevision.revision.desc()).limit(1))
    if latest and not latest.approved_at:
        amendment = latest.metadata_json.get(AMENDMENT)
        if amendment and not amendment.get("rejected_at"):
            return latest
    return None


def amend_validation_commands(
    plan: PlanRevision, commands: list[str], changes: Any,
    failed_commands: set[str], reason: Any, child_id: str,
) -> dict:
    if not isinstance(reason, str) or not reason.strip() or "\x00" in reason:
        raise ValueError("A parent validation amendment needs a diagnosis")
    if not isinstance(changes, list) or not changes:
        raise ValueError("Provide replacements for the failing parent validation commands")
    replacements: dict[str, str] = {}
    for change in changes:
        if not isinstance(change, dict) or set(change) != {"before", "after"}:
            raise ValueError("Each replacement needs exactly before and after commands")
        before, after = change["before"], change["after"]
        if not isinstance(before, str) or before not in failed_commands or before in replacements:
            raise ValueError("Each before command must exactly match a different failing parent command")
        if (not isinstance(after, str) or not after.strip() or after.strip() == before.strip()
                or "\x00" in after or len(after) > 16000):
            raise ValueError("Each after command must contain a changed, nonempty command")
        replacements[before] = after.strip()
    updated = {**plan.metadata_json, "validation_commands": [
        replacements.get(command, command) for command in commands
    ]}
    if delivery := updated.get("delivery"):
        updated["delivery"] = {
            **delivery,
            **{key: [replacements.get(command, command) for command in delivery.get(key, [])]
               for key in ("commands", "integration_commands")},
        }
        require_delivery(updated)
    inherited = plan.metadata_json.get(AMENDMENT, {}).get("replacements", {})
    updated[AMENDMENT] = {
        "child_id": child_id, "base_revision": plan.revision, "reason": reason.strip()[:4000],
        "changes": [
            {"before": before, "after": after} for before, after in replacements.items()
        ],
        "replacements": {
            **{original: replacements.get(command, command) for original, command in inherited.items()},
            **replacements,
        },
    }
    return updated
