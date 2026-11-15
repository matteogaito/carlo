from pathlib import Path

import pytest

from carlo.context_pack import ContextPackBudgetExceeded, ContextPackError, build_context_pack


def package(files: list[dict]) -> dict:
    return {
        "id": "wp-1", "title": "Implement parser", "position": 0,
        "objective": "The parser accepts quoted fields.", "files": files,
        "interfaces": ["parse(text: str) -> list[str] preserves input order"],
        "changes": {item["path"]: "Handle quoted fields" for item in files if item["mode"] != "read_only"},
        "constraints": ["Do not add dependencies"],
        "verification": {"commands": ["pytest -q tests/test_parser.py --tb=short"], "success": "Tests pass"},
        "done_when": ["Quoted fields are covered"], "budget": {"max_tool_calls": 20},
    }


def test_handoff_is_stable_and_preserves_contract_and_location_hints(tmp_path: Path) -> None:
    (tmp_path / "b.swift").write_text("source not supplied by Carlo\n")
    (tmp_path / "a.py").write_text("source not supplied by Carlo\n")
    files = [
        {"path": "b.swift", "mode": "edit", "reason": "Lease", "symbols": ["AccessLease", "Store.snapshot"], "ranges": [{"start": 30, "end": 40}, {"start": 10, "end": 12}]},
        {"path": "a.py", "mode": "read_only", "reason": "Contract"},
    ]
    first = build_context_pack(tmp_path, package(files), max_tokens=18_000)
    second = build_context_pack(tmp_path, package(list(reversed(files))), max_tokens=18_000)
    assert first == second
    assert first.index("File: a.py") < first.index("File: b.swift")
    assert "source not supplied by Carlo" not in first
    assert "AccessLease" in first and "Store.snapshot" in first
    assert "10-12, 30-40" in first
    assert "read_only" in first and "edit" in first
    assert "already human-approved" in first
    assert "Read the current source using your tools" in first
    for section in ("Objective:", "Changes:", "Interfaces:", "Constraints:", "Verification commands:", "Done when:"):
        assert section in first


@pytest.mark.parametrize("filename,source,symbols", [
    ("Lease.swift", "public actor AccessLease { func snapshot() {} }\nstruct Store { func snapshot() {} }", ["AccessLease", "Store.snapshot"]),
    ("incomplete.py", "def unfinished(\n", ["unfinished", "not_yet_written"]),
    ("model.rs", "trait Model { fn run(&self); }", ["Model.run"]),
])
def test_pi_owns_source_reads_and_symbol_interpretation(tmp_path, monkeypatch, filename, source, symbols):
    (tmp_path / filename).write_text(source)

    def unexpected_read(*args, **kwargs):
        raise AssertionError("Carlo must leave source inspection to Pi")

    monkeypatch.setattr(Path, "read_text", unexpected_read)
    result = build_context_pack(tmp_path, package([
        {"path": filename, "mode": "edit", "reason": "Pi inspects the code", "symbols": symbols},
    ]), max_tokens=18_000)
    assert source not in result
    assert all(symbol in result for symbol in symbols)


def test_source_size_does_not_change_handoff(tmp_path: Path) -> None:
    source = tmp_path / "large.py"
    item = package([{"path": "large.py", "mode": "edit", "reason": "Parser"}])
    source.write_text("small source\n")
    first = build_context_pack(tmp_path, item, max_tokens=2_000)
    source.write_text("large source\n" * 100_000)
    assert build_context_pack(tmp_path, item, max_tokens=2_000) == first


def test_handoff_budget_includes_brief_and_contract_without_truncation(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("value = 1\n")
    brief = "The API contract is stable. " * 100
    item = package([{"path": "a.py", "mode": "edit", "reason": "Parser"}])
    result = build_context_pack(tmp_path, item, brief=brief, max_tokens=32_000)
    assert result.startswith(f"Parent Brief:\n{brief}\n")
    with pytest.raises(ContextPackBudgetExceeded) as error:
        build_context_pack(tmp_path, item, brief=brief, max_tokens=100)
    assert error.value.estimated_tokens > 100


def test_handoff_rejects_project_escape_and_missing_required_files(tmp_path: Path) -> None:
    external = tmp_path.parent / "external.txt"
    external.write_text("secret")
    (tmp_path / "link.txt").symlink_to(external)
    with pytest.raises(ContextPackError, match="outside"):
        build_context_pack(tmp_path, package([{"path": "link.txt", "mode": "edit", "reason": "Parser"}]), max_tokens=32_000)
    with pytest.raises(ContextPackError, match="missing"):
        build_context_pack(tmp_path, package([{"path": "missing.py", "mode": "edit", "reason": "Parser"}]), max_tokens=32_000)
    result = build_context_pack(tmp_path, package([{"path": "new.swift", "mode": "create", "reason": "New file", "symbols": ["NewActor"]}]), max_tokens=32_000)
    assert "NewActor" in result and "new.swift" in result


def test_duplicate_files_are_rejected(tmp_path: Path) -> None:
    entry = {"path": "a.swift", "mode": "create", "reason": "New file"}
    with pytest.raises(ContextPackError, match="more than once"):
        build_context_pack(tmp_path, package([entry, entry]), max_tokens=32_000)


def test_retry_allows_removed_edits_but_preserves_path_and_read_only_checks(tmp_path: Path) -> None:
    item = package([{"path": "removed.py", "mode": "edit", "reason": "Remove obsolete code"}])
    assert "removed.py" in build_context_pack(tmp_path, item, max_tokens=32_000, allow_missing_edits=True)
    with pytest.raises(ContextPackError, match="missing"):
        build_context_pack(tmp_path, package([
            {"path": "contract.py", "mode": "read_only", "reason": "Contract"},
            {"path": "new.py", "mode": "create", "reason": "Implementation"},
        ]), max_tokens=32_000, allow_missing_edits=True)
    external = tmp_path.parent / "retry-external.py"
    external.write_text("secret")
    (tmp_path / "escape.py").symlink_to(external)
    with pytest.raises(ContextPackError, match="outside"):
        build_context_pack(tmp_path, package([
            {"path": "escape.py", "mode": "edit", "reason": "Invalid path"},
        ]), max_tokens=32_000, allow_missing_edits=True)


def test_legacy_package_is_refused_with_regeneration_instruction(tmp_path: Path) -> None:
    with pytest.raises(ContextPackError, match="legacy work package.*regenerate"):
        build_context_pack(tmp_path, {"title": "Old task", "prompt": "Implement everything"}, max_tokens=32_000)
