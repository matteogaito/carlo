"""Persist the parent starting point separately from verified checkpoints."""

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .git import GitWorkspace
from .models import Event, Task

async def ensure_parent_start(session: AsyncSession, task: Task) -> str:
    parent = await session.scalar(select(Task).where(Task.id == task.id).with_for_update())
    started = await session.scalar(select(Event).where(
        Event.task_id == parent.id, Event.type == "git.task_started",
    ).order_by(Event.sequence.desc()).limit(1))
    rework = await session.scalar(select(Event.sequence).where(
        Event.task_id == parent.id, Event.type == "task.rework.started",
    ).order_by(Event.sequence.desc()).limit(1))
    if started is not None and started.sequence > (rework or 0):
        return started.payload["checkpoint"]
    workspace = GitWorkspace(Path(parent.project.repository_path), parent.project.integration_branch)
    checkout = await workspace.start(parent.id, parent.title)
    checkpoint = await workspace._git("rev-parse", "HEAD", cwd=checkout.path)
    parent.branch_name, parent.worktree_path = checkout.branch, str(checkout.path)
    session.add(Event(task_id=parent.id, type="git.task_started", payload={
        "checkpoint": checkpoint, "branch": checkout.branch, "path": str(checkout.path),
    }))
    await session.flush()
    return checkpoint
