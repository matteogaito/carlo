import pytest

from carlo.work_package_escalation import work_package_changes


def package() -> dict:
    return {
        "id": "wp-1", "title": "Fix parser", "position": 0,
        "objective": "Parse the input", "files": [{"path": "src/parser.py", "mode": "edit", "reason": "Parser"}],
        "interfaces": ["parse(text) -> dict"],
        "changes": {"src/parser.py": "Handle valid input"},
        "constraints": ["No dependencies"],
        "verification": {"commands": ["pytest -q tests/test_parser.py"], "success": "Pass"},
        "done_when": ["Parser passes tests"], "budget": {"max_tool_calls": 20},
    }



def test_revisions_preserve_audit_evidence_without_requiring_text_equality():
    original = package()
    original["verification"]["success"] = "Più casi verificati"
    revised = {**original, "verification": {**original["verification"], "success": "Piu casi verificati"},
               "files": [*original["files"], {"path": "src/new.py", "mode": "create", "reason": "New"}],
               "changes": {**original["changes"], "src/new.py": "Create"}}
    changes = work_package_changes(original, revised)
    assert list(changes) == ["changes", "files", "verification"]
    assert changes["verification"]["before"]["success"] == "Più casi verificati"
    assert changes["verification"]["after"]["success"] == "Piu casi verificati"
    assert work_package_changes(original, original) == {}


@pytest.mark.parametrize("path", ["../outside.py", "/absolute.py"])
def test_revision_still_rejects_paths_outside_the_project(path):
    original = package()
    revised = {**original, "files": [{"path": path, "mode": "edit", "reason": "Bad"}], "changes": {path: "Edit"}}
    with pytest.raises(ValueError, match="project-relative"):
        work_package_changes(original, revised)


def test_malformed_revision_is_rejected():
    with pytest.raises(ValueError):
        work_package_changes(package(), {"objective": "Missing work contract"})


def test_read_only_change_error_identifies_the_conflicting_file():
    original = package()
    revised = {**original,
               "files": [*original["files"], {"path": "tests/navigation.swift", "mode": "read_only", "reason": "Inspect"}],
               "changes": {**original["changes"], "tests/navigation.swift": "Possibly edit"}}
    with pytest.raises(ValueError, match="read_only.*tests/navigation.swift"):
        work_package_changes(original, revised)
