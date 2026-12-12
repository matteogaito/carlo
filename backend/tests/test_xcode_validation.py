import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from carlo.test_reports import export_xcode_attachments, read_report, report_environment
from carlo.xcode_validation import capture, prepare_capture, read_results, result_summary, summarize_cases, test_cases as parse_cases


@pytest.mark.parametrize(("arguments", "inherits_team"), [
    (["build-for-testing", "-destination", "platform=macOS,arch=arm64"], True),
    (["test", "-sdk", "macosx"], True),
    (["test", "-destination", "platform=iOS Simulator"], False),
    (["test", "-sdk", "macosx", "CODE_SIGNING_ALLOWED=NO"], False),
    (["test", "-sdk", "macosx", "DEVELOPMENT_TEAM=OTHERTEAM1"], False),
    (["test", "-sdk", "macosx", "CODE_SIGN_STYLE=Manual"], False),
    (["test", "-sdk", "macosx", "-xcconfig", "Signing.xcconfig"], False),
    (["test-without-building", "-destination", "platform=macOS"], False),
    (["archive", "-destination", "platform=macOS"], False),
])
def test_xcode_capture_inherits_host_signing_only_for_macos_development(
    arguments, inherits_team, monkeypatch, tmp_path,
):
    monkeypatch.setattr("carlo.xcode_validation.sys.platform", "darwin")
    monkeypatch.setenv("CARLO_XCODE_DEVELOPMENT_TEAM", "ABCD123456")
    monkeypatch.setenv("CARLO_XCODEBUILD", "xcodebuild")
    monkeypatch.setenv("CARLO_XCODE_RESULTS", str(tmp_path))
    monkeypatch.delenv("XCODE_XCCONFIG_FILE", raising=False)
    calls = []

    def run(effective):
        calls.append(effective)
        return 0

    monkeypatch.setattr("carlo.xcode_validation.subprocess.call", run)
    assert capture(arguments) == 0
    assert len(calls) == 1
    assert ("DEVELOPMENT_TEAM=ABCD123456" in calls[0]) is inherits_team
    assert all(argument in calls[0] for argument in arguments)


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


@pytest.fixture
def fake_xcodebuild(tmp_path, monkeypatch):
    executable = tmp_path / "xcodebuild"
    executable.write_text(
        "#!/bin/sh\n"
        'while [ "$#" -gt 0 ] && [ "$1" != -resultBundlePath ]; do shift; done\n'
        '[ "$#" -ge 2 ] || exit 2\n'
        'case "$2" in *.xcresult) bundle="$2";; *) bundle="$2.xcresult";; esac\n'
        'mkdir "$bundle" || exit 65\n'
        'printf "fresh evidence\\n" > "$bundle/result"\n'
        'exit "${XCODE_TEST_EXIT_CODE:-0}"\n'
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    return executable


@pytest.mark.parametrize("invocation", ["absolute", "chain", "script"])
@pytest.mark.asyncio
async def test_xcode_capture_preserves_requested_paths_and_publishes_cases(
    tmp_path, monkeypatch, fake_xcodebuild, invocation,
):
    log = tmp_path / "validation-1.log"
    report_env = report_environment(log)
    report = Path(report_env["CARLO_TEST_REPORT_DIR"])
    requested = report / "original result.xcresult"
    arguments = 'test -resultBundlePath "$CARLO_TEST_REPORT_DIR/original result.xcresult" -only-testing:AppTests/Required'
    if invocation == "absolute":
        command = shlex.join([
            str(fake_xcodebuild), "test", "-resultBundlePath", str(requested),
            "-only-testing:AppTests/Required",
        ])
    else:
        command = f'xcodebuild {arguments} && test -f "$CARLO_TEST_REPORT_DIR/original result.xcresult/result"'
        if invocation == "script":
            script = tmp_path / "checks.sh"
            script.write_text(command)
            command = "bash checks.sh"
    capture_dir = tmp_path / "capture"
    prepared, environment = prepare_capture(command, capture_dir)
    result = subprocess.run(
        ["/bin/bash", "-o", "pipefail", "-c", prepared], env={**os.environ, **environment, **report_env},
        cwd=tmp_path, capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    records = list(capture_dir.glob("*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text())
    assert str(requested) in record["effective_arguments"]
    assert (requested / "result").read_text() == "fresh evidence\n"
    (requested / "result").unlink()
    requested.rmdir()

    async def read_object(bundle, reference=None):
        assert bundle.parent == capture_dir.resolve()
        assert (bundle / "result").read_text() == "fresh evidence\n"
        if reference:
            return {"targetName": {"_value": "AppTests"}, "tests": {"_values": [
                {"identifier": {"_value": "Required/testUnit"}, "testStatus": {"_value": "Success"}},
            ]}}
        return {"actions": {"_values": [{"actionResult": {"testsRef": {"id": {"_value": "cases"}}}}]}}

    monkeypatch.setattr("carlo.xcode_validation._object", read_object)
    (report / "pytest.xml").write_text('<testsuite><testcase classname="backend" name="test_api"/></testsuite>')
    results = await read_results(capture_dir)
    assert not result_summary(results)[1]
    await export_xcode_attachments(results, capture_dir, report)
    assert [(case["name"], case["status"]) for case in read_report(report)["cases"]] == [
        ("AppTests/Required/testUnit", "passed"), ("backend.test_api", "passed"),
    ]


@pytest.mark.asyncio
async def test_xcode_capture_never_archives_a_preexisting_bundle(tmp_path, fake_xcodebuild):
    previous = tmp_path / "old results.xcresult"
    previous.mkdir()
    marker = previous / "keep"
    marker.write_text("previous evidence")
    command = shlex.join(["xcodebuild", "test", "-resultBundlePath", previous.name])
    directory = tmp_path / "capture"
    prepared, environment = prepare_capture(command, directory)
    result = subprocess.run(
        ["/bin/bash", "-c", prepared], env={**os.environ, **environment}, cwd=tmp_path,
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 65
    assert marker.read_text() == "previous evidence"
    assert not list(directory.glob("*.xcresult"))
    results = await read_results(directory)
    assert "did not produce" in results[0]["error"]


@pytest.mark.parametrize("output", ["", " -resultBundlePath 'relative result'"])
def test_xcode_capture_archives_failed_runs_and_uses_unique_default_paths(tmp_path, fake_xcodebuild, output):
    directory = tmp_path / "capture"
    command, environment = prepare_capture("xcodebuild test-without-building" + output, directory)
    result = subprocess.run(
        ["/bin/bash", "-c", command], env={**os.environ, **environment, "XCODE_TEST_EXIT_CODE": "65"},
        cwd=tmp_path, capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 65
    bundles = list(directory.glob("*.xcresult"))
    assert len(bundles) == 1
    assert (bundles[0] / "result").is_file()
    if output:
        assert (tmp_path / "relative result.xcresult" / "result").is_file()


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


@pytest.mark.asyncio
async def test_report_directory_collects_unwrapped_test_bundles_once(tmp_path, monkeypatch):
    monkeypatch.setattr("carlo.xcode_validation.sys.platform", "darwin")
    report_dir = tmp_path.resolve() / "reports"
    capture_dir = tmp_path.resolve() / "captures"
    capture_dir.mkdir()
    report_dir.mkdir()
    wrapped = capture_dir / "wrapped.xcresult"
    for path in (wrapped, report_dir / "from-wrapper.xcresult", report_dir / "unwrapped.xcresult",
                 report_dir / "build-only.xcresult"):
        path.mkdir()
        (path / "kind").write_text("Build" if path.name.startswith("build") else "Test")
    (capture_dir / "wrapped.json").write_text(json.dumps({
        "bundle": str(wrapped), "arguments": ["test"], "source": str(report_dir / "from-wrapper.xcresult"),
    }))

    async def read_object(bundle, reference=None):
        assert bundle.parent == capture_dir
        if reference:
            return {"targetName": {"_value": "AppTests"}, "tests": {"_values": [
                {"identifier": {"_value": "Required/testUnit"}, "testStatus": {"_value": "Success"}},
            ]}}
        kind = (bundle / "kind").read_text()
        action = {"schemeCommandName": {"_value": kind}}
        if kind == "Test":
            action["actionResult"] = {"testsRef": {"id": {"_value": "cases"}}}
        return {"actions": {"_values": [action]}}

    monkeypatch.setattr("carlo.xcode_validation._object", read_object)
    reports = await read_results(capture_dir, report_dir)
    assert len(reports) == 2
    assert all(report["passed"] == 1 for report in reports)
    assert not result_summary(reports)[1]
