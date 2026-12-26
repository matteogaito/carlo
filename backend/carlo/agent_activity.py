import asyncio
from dataclasses import asdict, is_dataclass
import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

from sqlalchemy.ext.asyncio import AsyncSession

from .macos import capture_desktop
from .models import Discovery, Event, Task


TASK_AGENT_EVENTS = {"agent.execution_completed", "agent.execution_failed", "agent.idle_timeout"}


def public_metadata(value: Any) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            normalized = key.lower().replace("_", "").replace("-", "")
            if normalized in {"token", "cookie", "setcookie"} or normalized.endswith(("apikey", "accesstoken", "refreshtoken", "authtoken")) or any(part in normalized for part in ("authorization", "password", "secret", "credential")):
                continue
            if normalized in {"headers", "extraheaders"} and isinstance(item, dict):
                result[key] = {name: "[redacted]" for name in item}
            else:
                result[key] = public_metadata(item)
        return result
    if isinstance(value, (tuple, list)):
        return [public_metadata(item) for item in value]
    if isinstance(value, str) and "://" in value:
        def scrub(match):
            url = urlsplit(match.group())
            query = public_metadata(dict(parse_qsl(url.query)))
            return urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, urlencode(query), ""))
        return re.sub(r"(?:https?|ssh|git)://[^\s]+", scrub, value)
    return value


def configuration_id(configuration: dict) -> str:
    encoded = json.dumps(configuration, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def execution_configuration(profile: Any, *, resource_revisions: dict | None = None,
                            skill_revisions: dict | None = None, limits: dict | None = None) -> dict:
    model = profile.resolved_model
    metadata = (asdict(model) if is_dataclass(model) else dict(vars(model))) if model else {"external_id": profile.model}
    # Keep existing API-session snapshot identities unchanged when adding subscription support.
    if metadata.get("billing_mode") == "api":
        metadata.pop("billing_mode", None)
    if metadata.get("auth_connection") is None:
        metadata.pop("auth_connection", None)
    metadata = public_metadata(metadata)
    if metadata.get("base_url"):
        url = urlsplit(metadata["base_url"])
        query = public_metadata(dict(parse_qsl(url.query)))
        metadata["base_url"] = urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, urlencode(query), ""))
    return {
        "schema_version": 1, "runtime": "pi", "role": profile.name, "profile_id": profile.profile_id,
        "model": metadata, "effort": profile.effort, "tools": list(profile.tools),
        "pi_tools": [tool for tool in profile.tools if tool not in {"grep", "find", "ls"}],
        "permissions": public_metadata(profile.permissions), "skills": list(profile.skills),
        "standards": {kind: {"selection": profile.standards[kind],
                             "sha256": hashlib.sha256(content.encode()).hexdigest()}
                      for kind, content in profile.standard_instructions.items()},
        "packages": [public_metadata(asdict(package)) if is_dataclass(package) else package for package in profile.packages],
        "context_policy": public_metadata(profile.context_policy), "execution_policy": dict(profile.execution_policy),
        "resource_revisions": dict(resource_revisions or {}), "skill_revisions": dict(skill_revisions or {}),
        "limits": dict(limits or {}),
    }


def agent_selection(profile: Any, session_id: str, configuration: dict | None = None) -> dict[str, Any]:
    model = profile.resolved_model
    configuration = configuration if configuration is not None else execution_configuration(profile)
    return {
        "profile": profile.name,
        "profile_id": profile.profile_id,
        "provider": model.provider_slug if model else "pi",
        "model": model.external_id if model else profile.model,
        "session_id": session_id,
        "configuration_id": configuration_id(configuration), "configuration": configuration,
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


async def record_agent_event(session: AsyncSession, task_id: str, event: dict,
                             discovery_id: int | None = None, *, artifact_root: Path | None = None) -> None:
    if event.get("type") not in TASK_AGENT_EVENTS:
        return
    task = await session.get(Task, task_id)
    if task is None:
        return
    payload = {**event["payload"], "task_id": task_id, "parent_task_id": task.parent_task_id}
    if event["type"] == "agent.idle_timeout" and artifact_root is not None:
        directory = artifact_root.resolve() / task.id / "timeouts"
        payload.update(await asyncio.to_thread(capture_desktop, directory))
    session.add(Event(task_id=task_id, discovery_id=discovery_id, type=event["type"], payload=payload))
    await session.commit()


async def record_discovery_agent_event(session: AsyncSession, discovery_id: int, event: dict,
                                       proposal_id: str | None = None) -> None:
    discovery = await session.get(Discovery, discovery_id)
    if discovery is None:
        return
    if discovery.task_id:
        if event["type"] == "agent.selected":
            await record_agent_selection(session, discovery.task_id, event["payload"], discovery_id)
        else:
            await record_agent_event(session, discovery.task_id, event, discovery_id)
        return
    session.add(Event(discovery_id=discovery_id, type=event["type"],
                      payload={**event["payload"], "proposal_id": proposal_id}))
    await session.commit()


def summarize_agent_executions(records: list[dict]) -> dict:
    groups, seen = {}, set()
    for record in records:
        key = (record.get("task_id"), record.get("session_id"), record.get("job_id"))
        if key in seen:
            continue
        seen.add(key)
        identity = (record.get("profile"), record.get("provider"), record.get("model"))
        group = groups.setdefault(identity, {
            "profile": identity[0], "model_provider": identity[1], "model": identity[2],
            "jobs": 0, "completed": 0, "failed": 0, "retries": 0, "duration_seconds": 0.0,
            "verified": 0, "validation_failed": 0,
        })
        group["jobs"] += 1
        group["completed"] += record.get("outcome") == "completed"
        group["failed"] += record.get("outcome") == "failed"
        group["retries"] += bool(record.get("retry"))
        group["verified"] += record.get("validation_outcome") == "verified"
        group["validation_failed"] += record.get("validation_outcome") == "validation_failed"
        group["duration_seconds"] += max(0, float(record.get("duration_seconds", 0)))
    totals = {key: sum(group[key] for group in groups.values())
              for key in ("jobs", "completed", "failed", "duration_seconds", "verified", "validation_failed")}
    totals["duration_seconds"] = round(totals["duration_seconds"], 3)
    return {**totals, "by_profile": list(groups.values())}
