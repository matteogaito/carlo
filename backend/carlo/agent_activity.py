from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from .models import Event, Task


def agent_selection(profile: Any, session_id: str) -> dict[str, Any]:
    model = profile.resolved_model
    return {
        "profile": profile.name,
        "profile_id": profile.profile_id,
        "provider": model.provider_slug if model else "pi",
        "model": model.external_id if model else profile.model,
        "session_id": session_id,
    }


async def record_agent_selection(
    session: AsyncSession, task_id: str, payload: dict[str, Any],
    discovery_id: int | None = None,
) -> None:
    task = await session.get(Task, task_id)
    if task is None:
        return
    task.active_profile_id = payload.get("profile_id")
    session.add(Event(task_id=task_id, discovery_id=discovery_id,
                      type="agent.selected", payload={**payload, "parent_task_id": task.parent_task_id}))
    await session.commit()
