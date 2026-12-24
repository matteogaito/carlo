"""The single plan contract and provider loop used by Tasks and Discovery."""

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .models import Project
from .provider import (
    VISUAL_DESIGN_PROMPT, AgentEventHandler, AgentProfile, AgentResult, CodingAgentProvider, ProviderError,
)


class PlanningError(ValueError):
    pass


@dataclass(frozen=True)
class PlanningRequest:
    project: Project
    title: str
    goal: str
    session_id: str
    prompt_path: str | None = None
    handoff: str = ""
    instruction: str | None = None
    technical_plan: bool = False
    repository_path: str | None = None
    implementation_target: dict[str, Any] | None = None


@dataclass(frozen=True)
class PlanningQuestion:
    text: str


def proposal_source(proposal: dict[str, Any], state: dict[str, Any]) -> str:
    evidence = {
        "title": proposal.get("title"),
        "megaprompt": proposal.get("megaprompt"),
        "depends_on": proposal.get("depends_on", []),
        "summary": state.get("summary"),
        "findings": state.get("findings", []),
        "decisions": state.get("decisions", []),
        "unresolved_questions": state.get("unresolved_questions", []),
        "inspected_resources": state.get("inspected_resources", []),
        "commands": state.get("commands", []),
    }
    return hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Planner:
    def __init__(self, provider: CodingAgentProvider, profile: AgentProfile | None):
        self.provider = provider
        self.profile = profile
        self.last_result: AgentResult | None = None

    async def plan(
        self,
        request: PlanningRequest,
        on_event: AgentEventHandler | None = None,
        on_retry: AgentEventHandler | None = None,
    ) -> "PlanPayload | PlanningQuestion":
        instruction = request.instruction or planning_instruction(request)
        if not request.technical_plan:
            instruction = f"{VISUAL_DESIGN_PROMPT.read_text()}\n\n{instruction}"
        if request.implementation_target:
            instruction += "\nImplementation target: " + json.dumps(request.implementation_target)
            if request.technical_plan:
                instruction += "\nKeep each technical slice's context pack below the configured token budget. That budget is a safety ceiling, not a target: keep each slice small enough to implement and verify in one focused iteration."
            else:
                instruction += (
                    "\nSplit the parent into independently verifiable children small enough for this "
                    "implementation model. Split separate behaviors, interfaces, or repository areas that cannot "
                    "be understood and verified together; do not hide a broad child in many technical slices. "
                    "Each child gets a technical plan on its current checkout just before implementation."
                )
        if self.profile is not None and "carlo-planning" in self.profile.skills:
            instruction = f"/skill:carlo-planning {instruction}"
        original_instruction = instruction
        attempts = self.profile.execution_policy.get("max_attempts", 3) if self.profile else 3
        for attempt in range(attempts):
            async def publish(event):
                if event.get("type") in {"agent.execution_completed", "agent.execution_failed"}:
                    event["payload"]["retry"] = attempt > 0
                if on_event:
                    await on_event(event)
            try:
                self.last_result = await self.provider.run(
                    self.profile, instruction, request.repository_path or request.project.repository_path,
                    f"{request.session_id[:160]}-{uuid4().hex}", on_event=publish,
                )
                raw = json.loads(self.last_result.output)
                question = raw.get("question") if isinstance(raw, dict) else None
                if isinstance(question, str) and question.strip():
                    return PlanningQuestion(question.strip())
                output = PlanPayload.model_validate(raw)
                if not output.metadata.implementation_tasks:
                    raise ValueError("metadata.implementation_tasks must contain at least one complete work package")
                if request.technical_plan and any(
                    not isinstance(item, ImplementationTask) for item in output.metadata.implementation_tasks
                ):
                    raise ValueError("technical planning must return one or more complete work packages")
                if not request.technical_plan and any(
                    not isinstance(item, FeatureTask) for item in output.metadata.implementation_tasks
                ):
                    raise ValueError("parent planning must return feature-level children without file scopes")
                if not request.technical_plan and not (output.metadata.validation_commands or request.project.validation_commands):
                    raise ValueError("parent plan needs final integration validation commands")
                if not request.technical_plan:
                    require_delivery(output.metadata.model_dump())
                return output
            except ProviderError as error:
                raise PlanningError(str(error)) from error
            except ValueError as error:
                if attempt == attempts - 1:
                    raise PlanningError(f"planner returned incomplete work packages: {error}") from error
                if on_retry:
                    await on_retry({"attempt": attempt + 1, "error": str(error)})
                instruction = original_instruction + "\n" + (
                    "The previous plan is invalid. Regenerate the entire JSON plan with "
                    + ("one or more complete technical work packages" if request.technical_plan else "feature-level child outcomes without file lists or edits")
                    + "; do not return a partial patch. "
                    f"Validation errors:\n{error}"
                )
        raise AssertionError("unreachable")


class DeliveryArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    path: str = Field(min_length=1)
    label: str = ""

    @field_validator("path")
    @classmethod
    def relative_artifact(cls, value: str) -> str:
        if value.startswith("/") or any(part in {"", ".", ".."} for part in value.split("/")):
            raise ValueError("artifact path must be project-relative without traversal")
        return value


class DeliveryContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    summary: str = Field(min_length=1)
    evidence: list[str] = Field(min_length=1)
    outputs: list[str] = Field(min_length=1)
    commands: list[str] = Field(min_length=1)
    artifacts: list[DeliveryArtifact] = Field(default_factory=list)
    integration_commands: list[str] = Field(default_factory=list)

    @field_validator("evidence", "outputs", "commands", "integration_commands")
    @classmethod
    def nonblank_entries(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError("delivery entries must not be blank")
        return values


def require_delivery(metadata: dict[str, Any]) -> DeliveryContract:
    if not metadata.get("delivery"):
        raise ValueError(
            "delivery procedure is unresolved: inspect project Markdown and apply the shared "
            "delivery defaults; ask about consequential choices; metadata.delivery is required"
        )
    delivery = DeliveryContract.model_validate(metadata["delivery"])
    if set([*delivery.commands, *delivery.integration_commands]) - set(metadata.get("validation_commands") or []):
        raise ValueError("delivery and integration commands must be included in final validation_commands")
    return delivery


class PlanMetadata(BaseModel):
    delivery: DeliveryContract | None = None  # Legacy records and technical slices remain readable.
    title: str | None = None
    description: str | None = None
    key_points: list[str] = Field(default_factory=list)
    implementation_tasks: list["ImplementationTask | FeatureTask"] = Field(default_factory=list)
    skills: list[str]
    packages: list[str] = Field(default_factory=list)
    implementation_phases: list[str] = Field(default_factory=list)
    validation_commands: list[str] = Field(description="Shell programs executed with bash -o pipefail -c in the project checkout. Quote paths and literal arguments.")
    browser_validation: bool
    build_required: bool
    run_required: bool
    deployment_expected: bool
    risk_flags: list[str]
    affected_areas: list[str]

    @model_validator(mode="after")
    def ordered_packages(self) -> "PlanMetadata":
        ids = [item.id for item in self.implementation_tasks]
        if len(ids) != len(set(ids)):
            raise ValueError("implementation_tasks ids must be unique")
        if [item.position for item in self.implementation_tasks] != list(range(len(ids))):
            raise ValueError("implementation_tasks positions must be zero-based and ordered")
        return self


class FileRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: int = Field(ge=1)
    end: int = Field(ge=1)

    @model_validator(mode="after")
    def ordered(self) -> "FileRange":
        if self.end < self.start:
            raise ValueError("range end must be at least start")
        return self


class PackageFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    mode: Literal["edit", "read_only", "create"]
    ranges: list[FileRange] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1)

    @field_validator("path")
    @classmethod
    def project_relative_path(cls, value: str) -> str:
        if value.startswith("/") or any(part in {".", "..", ""} for part in value.split("/")):
            raise ValueError("file path must be project-relative and cannot traverse directories")
        return value


class PackageVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    commands: list[str] = Field(min_length=1, description="Shell programs executed with bash -o pipefail -c in the project checkout. Quote paths and literal arguments.")
    success: str = Field(min_length=1)


class PackageBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_tool_calls: int = Field(default=30, ge=1, le=50)


class ImplementationTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    position: int = Field(ge=0)
    objective: str = Field(min_length=1)
    files: list[PackageFile] = Field(min_length=1)
    interfaces: list[str] = Field(min_length=1)
    changes: dict[str, str] = Field(min_length=1)
    constraints: list[str]
    verification: PackageVerification
    done_when: list[str] = Field(min_length=1)
    budget: PackageBudget = Field(default_factory=PackageBudget)

    @model_validator(mode="after")
    def changes_match_editable_files(self) -> "ImplementationTask":
        editable = {item.path for item in self.files if item.mode in {"edit", "create"}}
        if set(self.changes) != editable or any(not value.strip() for value in self.changes.values()):
            issues = []
            if missing := editable - set(self.changes):
                issues.append(f"changes is missing edit/create instructions for: {', '.join(sorted(missing))}")
            if extra := set(self.changes) - editable:
                issues.append(f"changes includes read_only or unlisted files: {', '.join(sorted(extra))}")
            if blank := [path for path, instruction in self.changes.items() if not instruction.strip()]:
                issues.append(f"changes has empty instructions for: {', '.join(sorted(blank))}")
            raise ValueError("changes must describe every edit/create file and no other file; " + "; ".join(issues))
        return self


class FeatureTask(BaseModel):
    """Approved feature outcome; technical file choices are made at execution time."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    position: int = Field(ge=0)
    objective: str = Field(min_length=1)
    interfaces: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    done_when: list[str] = Field(min_length=1)
    delivery: DeliveryContract | None = None

    @model_validator(mode="after")
    def downloadable_delivery(self) -> "FeatureTask":
        if self.delivery is not None and not self.delivery.artifacts:
            raise ValueError("child delivery must declare at least one Download artifact")
        return self


class PlanPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brief_markdown: str = Field(min_length=1)
    plan_markdown: str = Field(min_length=1)
    metadata: PlanMetadata



def work_package_example() -> dict[str, Any]:
    """The exact shape a single `implementation_tasks` entry must have.

    Shared by the planning prompt and the escalation prompt so a diagnosing
    model is never left to guess field names for the package it must emit.
    """
    return {
        "id": "stable id",
        "title": "concise task title",
        "position": 0,
        "objective": "one to three sentence observable outcome",
        "files": [
            {
                "path": "project-relative path",
                "mode": "edit | read_only | create",
                "reason": "why this file is needed",
            }
        ],
        "interfaces": ["approved interface or behavioral contract"],
        "changes": {"project-relative path": "concrete instruction"},
        "constraints": [],
        "verification": {"commands": ["runnable focused test command"], "success": "success criterion"},
        "done_when": ["observable acceptance criterion"],
        "budget": {"max_tool_calls": 30},
    }


def feature_task_example() -> dict[str, Any]:
    return {
        "id": "stable id",
        "title": "observable feature outcome",
        "position": 0,
        "objective": "what this child must deliver",
        "interfaces": ["contract with earlier or later children"],
        "constraints": [],
        "done_when": ["observable acceptance criterion"],
        "delivery": None,
    }


def planning_instruction(request: PlanningRequest, *, fresh_rework: bool = False) -> str:
    contract = {
        "brief_markdown": "evidence-oriented repository understanding",
        "plan_markdown": "concrete implementation plan",
        "metadata": {
            "delivery": None if request.technical_plan else {
                "summary": "Agreed procedure and prerequisites for delivering this feature",
                "evidence": ["project Markdown, Discovery user decision, or shared default and supporting repository files"],
                "outputs": ["exact artifact or delivered checkout path"],
                "commands": ["verified production and artifact-check commands, also in validation_commands"],
                "artifacts": [{"path": "project-relative packaged file for Download, e.g. dist/App.zip", "label": "Human-readable artifact name"}],
                "integration_commands": ["exact integration checks, also in validation_commands and runnable manually through project Actions"],
            },
            "title": "short implementation title",
            "description": "concise description of the approved approach",
            "key_points": [],
            "implementation_tasks": [work_package_example() if request.technical_plan else feature_task_example()],
            "skills": [],
            "implementation_phases": [],
            "validation_commands": [],
            "browser_validation": False,
            "build_required": False,
            "run_required": False,
            "deployment_expected": False,
            "risk_flags": [],
            "affected_areas": [],
        },
    }
    rework = (
        "This is a fresh rework. Start again from the original request and current "
        "repository; do not continue the failed implementation or treat its old plan "
        "as authoritative.\n"
        if fresh_rework
        else ""
    )
    prompt = f"Original Markdown request: {request.prompt_path}\n" if request.prompt_path else ""
    guidance = (
        "This is technical planning for one approved child on its current checkout. Inspect the actual code, "
        "choose the files and concrete changes, then return one or more ordered technical work packages. "
        "Search every caller of any interface you will change and list the expected affected files. "
        "The file list is guidance; later necessary changes outside it are warnings, not approval blockers. "
        "Split the approved child now when one package would be too large; these packages are internal execution slices, "
        "not child Tasks, and they must never require a later sub-split. "
        "Together the packages must preserve the approved objective, interfaces, constraints, and acceptance criteria. "
        "Use zero-based package positions, runnable focused verification commands, and estimate max_tool_calls between 1 and 50. "
        "Planning is read-only; the executor will implement the slices in order. "
        if request.technical_plan else
        "A parent feature plan must have runnable final integration validation commands, from its metadata "
        "or the project configuration. Plan the full dependency chain under one parent, with as many ordered "
        "child outcomes as independent verification requires. Describe behavior, contracts, constraints, and "
        "acceptance criteria. Do not choose files, edits, or tool budgets for children yet; a technical planner "
        "will inspect the actual checkout immediately before each child executes. "
        "When a child produces its own Download package, set that child's delivery to a contract with "
        "the same fields as metadata.delivery. Its commands run on that child's final slice. "
    )
    return (
        rework + f"Inspect the repository and plan task {request.title}: {request.goal}\n"
        f"{prompt}"
        f"Project policies: {json.dumps(request.project.policies)}\n"
        f"Project validation commands: {json.dumps(request.project.validation_commands)}\n"
        "If one high-impact answer is still required, return only "
        '{"question":"the single focused question"}. Ask no low-risk implementation questions. '
        + guidance
        +
        "Return only JSON matching this shape:\n"
        f"{json.dumps(contract)}"
        + (f"\nPlanning handoff:\n{request.handoff}" if request.handoff else "")
    )
