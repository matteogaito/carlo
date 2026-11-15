"""Schema validation and an audit trail for technical-plan revisions."""

from typing import Any

from .planning import ImplementationTask


def work_package_changes(original: dict[str, Any], revised: dict[str, Any]) -> dict[str, Any]:
    before = ImplementationTask.model_validate(original).model_dump()
    after = ImplementationTask.model_validate(revised).model_dump()
    return {
        name: {"before": before[name], "after": after[name]}
        for name in sorted(before)
        if before[name] != after[name]
    }
