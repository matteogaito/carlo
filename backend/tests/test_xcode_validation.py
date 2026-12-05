import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from carlo.xcode_validation import prepare_capture, read_results, result_summary, summarize_cases, test_cases as parse_cases


def test_structured_test_selection_keeps_skips_distinct_and_matches_exact_methods():
    tree = {"targetName": {"_value": "AppUITests"}, "tests": {"_values": [
        {"identifier": {"_value": "HomeTests/testOpen()"}, "testStatus": {"_value": "Success"}},
        {"identifier": {"_value": "HomeTests/testOpenLonger()"}, "testStatus": {"_value": "Skipped"}},
    ]}}
    cases = parse_cases(tree)
    report = summarize_cases(cases, ["AppUITests/HomeTests"])
    assert (report["passed"], report["failed"], report["skipped"]) == (1, 0, 1)
    assert result_summary([{**report, "bundle": "results.xcresult"}])[1]
    exact = summarize_cases(cases, ["AppUITests/HomeTests/testOpen"])
    assert (exact["passed"], exact["skipped"]) == (1, 0)
    assert summarize_cases(cases, ["AppUITests/HomeTests/testOpe"])["missing"]
    summary, rejected = result_summary([{**summarize_cases(cases, ["AppUITests/HomeTests/testOpenLonger"]), "bundle": "results.xcresult"}])
    assert rejected and "0 passed, 0 failed, 1 skipped" in summary
    assert "No tests executed their checks" in summary


@pytest.mark.parametrize("chain", [False, True])
def test_xcode_capture_preserves_prior_results_and_shell_syntax(tmp_path, monkeypatch, chain):
    executable = tmp_path / "xcodebuild"
    executable.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\nexit 0\n")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    previous = tmp_path / "old results.xcresult"
    previous.mkdir()
    marker = previous / "keep"
    marker.write_text("previous evidence")
    command = f"{shlex.quote(str(executable)) if not chain else 'xcodebuild'} test -resultBundlePath {shlex.quote(str(previous))} -only-testing:AppTests/Required"
    if chain:
        command = "mkdir -p 'space folder' && " + command + " | cat"
    directory = tmp_path / "capture"
    prepared, environment = prepare_capture(command, directory)
    for _ in range(2):
        result = subprocess.run(["/bin/bash", "-o", "pipefail", "-c", prepared], env={**os.environ, **environment}, cwd=tmp_path, capture_output=True, text=True, timeout=5)
        assert result.returncode == 0, result.stderr
    records = [json.loads(path.read_text()) for path in directory.glob("*.json")]
    assert len(records) == 2 and records[0]["bundle"] != records[1]["bundle"]
    assert marker.read_text() == "previous evidence"
    for record in records:
        assert str(previous) in record["arguments"]
        assert str(previous) not in record["effective_arguments"]
        assert "-only-testing:AppTests/Required" in record["effective_arguments"]


@pytest.mark.asyncio
async def test_xcresult_reader_uses_case_statuses_and_reports_unreadable_evidence(tmp_path, monkeypatch):
    bundle = tmp_path / "new.xcresult"
    bundle.mkdir()
    (tmp_path / "run.json").write_text(json.dumps({"bundle": str(bundle), "arguments": ["test", "-only-testing:AppUITests/HomeTests"]}))

    async def read_object(path, reference=None):
        if reference:
            return {"targetName": {"_value": "AppUITests"}, "tests": {"_values": [
                {"identifier": {"_value": "HomeTests/testOpen()"}, "testStatus": {"_value": "Skipped"}},
            ]}}
        return {"actions": {"_values": [{"actionResult": {"testsRef": {"id": {"_value": "reference"}}}}]}}

    monkeypatch.setattr("carlo.xcode_validation._object", read_object)
    reports = await read_results(tmp_path)
    assert reports[0]["skipped"] == 1
    assert result_summary(reports)[1]
    bundle.rmdir()
    reports = await read_results(tmp_path)
    assert "did not produce" in reports[0]["error"]
    assert result_summary(reports)[1]
