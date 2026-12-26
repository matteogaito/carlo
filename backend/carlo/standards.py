"""Resolve the selected instructions without enabling a whole Pi package."""

import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import PiPackage, PiRuntimeSettings, Project


BUILTINS = {"development": "carlo-development", "deployment": "carlo-deploy"}


class Standards(BaseModel):
    model_config = ConfigDict(extra="forbid")
    development: str | None = None
    deployment: str | None = None


def effective(runtime: PiRuntimeSettings | None, project: Project | None) -> dict[str, str]:
    overrides = project.policies.get("cicd", {}).get("standards", {}) if project else {}
    return {**BUILTINS, **(runtime.standards if runtime else {}), **overrides}


async def check_package_change(session: AsyncSession, package_id: int, skills: list[str]) -> None:
    """Keep global and per-project standards resolvable across package changes."""
    runtime = await session.get(PiRuntimeSettings, 1)
    project_standards = Project.policies["cicd"]["standards"]
    projects = await session.scalars(select(project_standards).where(project_standards.is_not(None)))
    prefix = f"{package_id}:"
    for selection in [runtime.standards if runtime else {}, *projects]:
        for value in (selection or {}).values():
            if value and value.startswith(prefix) and value.removeprefix(prefix) not in skills:
                raise ValueError(f"Pi skill is in use as a standard: {value.removeprefix(prefix)}")


async def instructions(session: AsyncSession, selections: dict[str, str]) -> dict[str, str]:
    from .pi_packages import PiPackageError, PiPackageManager

    result = {}
    for kind, selection in selections.items():
        if kind == "deployment" and selection == "disabled":
            result[kind] = "Deployment is disabled for this project. Skip release preparation and deployment."
            continue
        if selection == BUILTINS[kind]:
            path = Path(__file__).resolve().parents[2] / "skills" / selection / "SKILL.md"
        else:
            package_id, _, name = selection.partition(":")
            if not re.fullmatch(r"[1-9][0-9]{0,18}", package_id) or int(package_id) >= 2**63 or not name:
                raise ValueError(f"Invalid {kind} standard")
            package = await session.get(PiPackage, int(package_id))
            if (not package or not package.enabled or not package.active_artifact_path
                    or name not in package.resources.get("skills", [])):
                raise ValueError(f"Unavailable {kind} standard: {name}")
            try:
                path = PiPackageManager.skill_file(Path(package.active_artifact_path), name)
            except (PiPackageError, OSError, ValueError) as error:
                raise ValueError(f"Invalid {kind} skill: {name}") from error
        try:
            content = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as error:
            raise ValueError(f"Cannot read {kind} standard") from error
        # Both standards and the shared policy must fit in Pi's single prompt argument.
        if not content or "\x00" in content or len(content.encode()) > 32768:
            raise ValueError(f"Expected a nonempty {kind} skill of at most 32 KiB")
        result[kind] = content
    return result
