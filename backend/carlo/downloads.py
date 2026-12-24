"""Archive explicitly declared delivery files independently of mutable checkouts."""

import asyncio
import hashlib
import os
import shutil
import stat
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Event, Task
from .planning import DeliveryContract

DISCOVERY_BUILD_ROOT = Path(__file__).resolve().parents[2] / "dist" / "carlo-discovery"
DISCOVERY_BUILD_NAMES = {
    "darwin-arm64": "carlo-discovery-darwin-arm64",
    "linux-amd64": "carlo-discovery-linux-amd64",
    "windows-amd64": "carlo-discovery-windows-amd64.exe",
}


def discovery_binary(platform: str) -> Path | None:
    name = DISCOVERY_BUILD_NAMES.get(platform)
    if name is None:
        return None
    path = DISCOVERY_BUILD_ROOT / name
    return path if path.is_file() and not path.is_symlink() else None


class DeliveryError(ValueError):
    pass


def _copy_artifacts(repository: Path, destination: Path, delivery: DeliveryContract) -> list[dict]:
    files = []
    destination.mkdir(parents=True, mode=0o700)
    try:
        for item in delivery.artifacts:
            parts = item.path.split("/")
            if parts[-1].startswith(".") or ".git" in parts:
                raise DeliveryError(f"hidden files and Git metadata cannot be downloads: {item.path}")
            directory = os.open(repository.resolve(), os.O_RDONLY | os.O_DIRECTORY)
            try:
                for part in parts[:-1]:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                    os.close(directory)
                    directory = child
                source = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            finally:
                os.close(directory)
            with os.fdopen(source, "rb") as incoming:
                before = os.fstat(incoming.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                    raise DeliveryError(f"delivery must be a regular file without hard links; package app directories as ZIP or DMG: {item.path}")
                identity = uuid4().hex
                path = destination / identity
                digest = hashlib.sha256()
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as outgoing:
                    remaining = before.st_size
                    while remaining:
                        block = incoming.read(min(1024 * 1024, remaining))
                        if not block:
                            raise DeliveryError(f"delivery changed while being archived: {item.path}")
                        digest.update(block)
                        outgoing.write(block)
                        remaining -= len(block)
                after = os.fstat(incoming.fileno())
                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise DeliveryError(f"delivery changed while being archived: {item.path}")
                files.append({"id": identity, "name": parts[-1], "label": item.label or parts[-1],
                              "source": item.path, "size_bytes": before.st_size, "sha256": digest.hexdigest()})
        return files
    except Exception:
        shutil.rmtree(destination)
        raise


async def archive_delivery(
    session: AsyncSession, task: Task, repository: Path, artifact_root: Path,
    checkpoint: str, delivery: DeliveryContract, *, verified: bool = True,
) -> Event | None:
    if not delivery.artifacts:
        return None
    existing = await session.scalar(select(Event).where(
        Event.task_id == task.id, Event.type == "delivery.published",
        Event.payload["commit_sha"].astext == checkpoint,
    ).order_by(Event.sequence.desc()).limit(1))
    if verified and existing is not None and existing.payload.get("verified", True):
        return existing
    archive_id = uuid4().hex
    try:
        files = await asyncio.to_thread(_copy_artifacts, repository, artifact_root.resolve() / "downloads" / archive_id, delivery)
    except (OSError, ValueError) as error:
        raise DeliveryError(f"could not archive delivery: {error}") from error
    event = Event(task_id=task.id, type="delivery.published", payload={
        "project_id": task.project_id, "archive_id": archive_id, "commit_sha": checkpoint,
        "instructions": delivery.summary, "files": files,
        "verified": verified,
    })
    session.add(event)
    await session.flush()
    return event


def download_entries(event: Event, project_name: str, project_key: str, task_title: str) -> list[dict]:
    return [{**{key: item[key] for key in ("id", "name", "label", "size_bytes", "sha256")},
             "delivery_id": event.sequence, "project_id": event.payload["project_id"],
             "project_name": project_name, "project_key": project_key, "task_id": event.task_id,
             "task_title": task_title, "commit_sha": event.payload["commit_sha"],
             "instructions": event.payload["instructions"], "created_at": event.created_at,
             "verified": event.payload.get("verified", True),
             "url": f"/api/downloads/{event.sequence}/{item['id']}"}
            for item in event.payload["files"]]


def archived_file(artifact_root: Path, event: Event, file_id: str) -> tuple[Path, str]:
    item = next((item for item in event.payload["files"] if item["id"] == file_id), None)
    if item is None:
        raise DeliveryError("download not found")
    root = (artifact_root / "downloads").resolve()
    path = root / event.payload["archive_id"] / item["id"]
    if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
        raise DeliveryError("archived download is missing")
    return path, item["name"]
