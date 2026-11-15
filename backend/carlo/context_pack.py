"""Bounded work instructions for Pi; source inspection belongs to the agent."""

from pathlib import Path
from typing import Any

from .planning import ImplementationTask


class ContextPackError(ValueError):
    pass


class ContextPackBudgetExceeded(ContextPackError):
    def __init__(self, estimated_tokens: int, max_tokens: int) -> None:
        self.estimated_tokens = estimated_tokens
        self.max_tokens = max_tokens
        super().__init__(
            f"work instructions need about {estimated_tokens} tokens, above the {max_tokens}-token budget; replan into smaller packages"
        )


def build_context_pack(
    repository: Path,
    package: dict[str, Any],
    *,
    max_tokens: int,
    brief: str = "",
    allow_missing_edits: bool = False,
) -> str:
    """Validate the work contract and paths without reading or parsing source."""
    if max_tokens < 1:
        raise ValueError("max_tokens must be positive")
    if "prompt" in package and "objective" not in package:
        raise ContextPackError("legacy work package cannot execute; regenerate the plan into complete work packages and approve the new revision")
    try:
        item = ImplementationTask.model_validate(package)
    except ValueError as error:
        raise ContextPackError(f"incomplete work package: {error}") from error
    root = repository.resolve()
    if len({entry.path for entry in item.files}) != len(item.files):
        raise ContextPackError("work package lists a file more than once")

    parts = ([f"Parent Brief:\n{brief}"] if brief else []) + [
        "This work package is already human-approved. Implement it now; do not brainstorm, propose another design, or wait for approval.",
        "Read the current source using your tools before changing it. Inspect relevant callers and tests yourself; source code is not embedded in this handoff.",
        "Symbols and line ranges below are planner hints to verify against the current checkout, not source extracted or validated by Carlo.",
        "The file list guides implementation; it is not a blocking edit boundary. Change other project files when needed for the goal and explain why. Carlo records scope divergences as warnings on the parent task.",
        f"Objective: {item.objective}",
        "Changes:",
        *(f"- {path}: {item.changes[path]}" for path in sorted(item.changes)),
        "Interfaces:",
        *(f"- {contract}" for contract in item.interfaces),
        "Constraints:",
        *(f"- {constraint}" for constraint in item.constraints),
        "Verification commands:",
        *(f"- {command}" for command in item.verification.commands),
        f"Verification succeeds when: {item.verification.success}",
        "Done when:",
        *(f"- {check}" for check in item.done_when),
        "File scope and inspection hints:",
    ]
    for entry in sorted(item.files, key=lambda file: file.path):
        path = (root / entry.path).resolve()
        if not path.is_relative_to(root):
            raise ContextPackError(f"file is outside the project: {entry.path}")
        if not path.exists():
            if entry.mode != "create" and not (allow_missing_edits and entry.mode == "edit"):
                raise ContextPackError(f"file is missing: {entry.path}")
        elif not path.is_file():
            raise ContextPackError(f"not a regular file: {entry.path}")
        parts.append(f"File: {entry.path} ({entry.mode}; reason: {entry.reason})")
        if entry.symbols:
            parts.append(f"Symbols to inspect: {', '.join(entry.symbols)}")
        if entry.ranges:
            ranges = sorted({(span.start, span.end) for span in entry.ranges})
            parts.append("Lines to inspect: " + ", ".join(f"{start}-{end}" for start, end in ranges))
    pack = "\n".join(parts) + "\n"
    estimated_tokens = (len(pack.encode("utf-8")) + 2) // 3
    if estimated_tokens > max_tokens:
        raise ContextPackBudgetExceeded(estimated_tokens, max_tokens)
    return pack
