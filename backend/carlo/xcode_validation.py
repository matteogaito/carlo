"""Capture each Xcode test invocation and read its structured result bundle."""

import asyncio
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory


def prepare_capture(command: str, directory: Path) -> tuple[str, dict[str, str]]:
    try:
        arguments = shlex.split(command)
    except ValueError:
        arguments = []
    executable = shutil.which("xcodebuild")
    if arguments and Path(arguments[0]).name == "xcodebuild":
        executable = shutil.which(arguments[0])
    if not executable:
        return command, {}
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / "bin"
    binary.mkdir()
    wrapper = binary / "xcodebuild"
    wrapper.write_text(
        "#!/bin/sh\nexec " + shlex.join([sys.executable, str(Path(__file__).resolve())]) + ' "$@"\n'
    )
    wrapper.chmod(0o755)
    environment = {
        "PATH": str(binary) + os.pathsep + os.environ.get("PATH", ""),
        "CARLO_XCODEBUILD": str(Path(executable).resolve()),
        "CARLO_XCODE_RESULTS": str(directory),
    }
    # shortcut: absolute xcodebuild calls inside shell programs bypass PATH; require explicit capture support if used.
    if arguments and Path(arguments[0]).is_absolute() and Path(arguments[0]).name == "xcodebuild":
        if not any(character in command for character in "$`&|;<>\n"):
            command = shlex.join([str(wrapper), *arguments[1:]])
    return command, environment


def _snapshot_bundle(source: Path, archive: Path) -> None:
    if source.resolve() in archive.parents:
        raise ValueError("the result bundle contains the CARLO archive directory")

    def ignore_non_bundle_entries(directory: str, names: list[str]) -> list[str]:
        ignored = []
        for name in names:
            mode = (Path(directory) / name).lstat().st_mode
            if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                ignored.append(name)
        return ignored

    with TemporaryDirectory(prefix="xcode-capture-", dir=archive.parent) as temporary:
        staging = Path(temporary) / archive.name
        shutil.copytree(source, staging, ignore=ignore_non_bundle_entries)
        staging.rename(archive)


def macos_development_team(arguments: list[str]) -> str:
    team = os.getenv("CARLO_XCODE_DEVELOPMENT_TEAM", "")
    if not team or sys.platform != "darwin" or not {"build", "build-for-testing", "test"}.intersection(arguments):
        return ""
    if {"archive", "test-without-building", "-xctestrun", "-xcconfig"}.intersection(arguments) or os.getenv("XCODE_XCCONFIG_FILE"):
        return ""
    if any(argument.startswith((
        "DEVELOPMENT_TEAM=", "DEVELOPMENT_TEAM[", "CODE_SIGN_IDENTITY=", "CODE_SIGN_IDENTITY[",
        "PROVISIONING_PROFILE", "CODE_SIGN_STYLE=Manual", "CODE_SIGNING_ALLOWED=NO",
    )) for argument in arguments):
        return ""
    platforms = [
        value.startswith("macosx") if option == "-sdk" else "platform=macOS" in value.split(",")
        for option, value in zip(arguments, arguments[1:]) if option in {"-destination", "-sdk"}
    ]
    return team if platforms and all(platforms) else ""


def capture(arguments: list[str]) -> int:
    executable = os.environ["CARLO_XCODEBUILD"]
    team = macos_development_team(arguments)
    if team and not re.fullmatch(r"[A-Z0-9]{10}", team):
        print("CARLO: CARLO_XCODE_DEVELOPMENT_TEAM must be a 10-character Apple team ID.", file=sys.stderr)
        return 2
    if not {"test", "test-without-building"}.intersection(arguments):
        if team:
            print(f"CARLO: Xcode development signing team: {team}", flush=True)
            arguments = [*arguments, f"DEVELOPMENT_TEAM={team}"]
        return subprocess.call([executable, *arguments])
    directory = Path(os.environ["CARLO_XCODE_RESULTS"])
    identity = uuid.uuid4().hex
    bundle = directory / f"{identity}.xcresult"
    effective = list(arguments)
    if team:
        effective.append(f"DEVELOPMENT_TEAM={team}")
    sources = []
    if "-resultBundlePath" in arguments:
        index = arguments.index("-resultBundlePath") + 1
        if index == len(arguments) or not arguments[index]:
            return subprocess.call([executable, *arguments])
        requested = Path(arguments[index]).absolute()
        candidates = [requested]
        if requested.suffix != ".xcresult":
            candidates.append(requested.with_name(requested.name + ".xcresult"))
        sources = [path for path in candidates if not os.path.lexists(path)]
    else:
        effective.extend(["-resultBundlePath", str(bundle)])
    record = {"bundle": str(bundle), "arguments": arguments, "effective_arguments": effective}
    record_path = directory / f"{identity}.json"
    record_path.write_text(json.dumps(record))
    print("CARLO: Xcode invocation: " + shlex.join([executable, *effective]), flush=True)
    exit_code = subprocess.call([executable, *effective])
    source = next((path for path in sources if not path.is_symlink() and path.is_dir()), None)
    if source is not None:
        record["source"] = str(source.resolve())
        try:
            _snapshot_bundle(source, bundle)
        except (OSError, ValueError) as error:
            record["capture_error"] = f"Could not archive Xcode result bundle: {error}"
        record_path.write_text(json.dumps(record))
    return exit_code


async def _object(bundle: Path, reference: str | None = None) -> dict:
    arguments = ["/usr/bin/xcrun", "xcresulttool", "get", "object", "--legacy", "--path", str(bundle), "--format", "json"]
    if reference:
        arguments.extend(["--id", reference])
    process = await asyncio.create_subprocess_exec(
        *arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 15)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:
        raise ValueError(stderr.decode(errors="replace")[-1000:] or "xcresulttool failed")
    value = json.loads(stdout)
    if not isinstance(value, dict):
        raise ValueError("xcresulttool returned no result object")
    return value


def test_cases(node: dict, target: str = "") -> list[dict]:
    target = node.get("targetName", {}).get("_value", target)
    status = node.get("testStatus", {}).get("_value")
    if status is not None:
        identifier = node.get("identifier", {}).get("_value", "")
        return [{"id": f"{target}/{identifier.removesuffix('()')}", "status": status,
                 "duration": node.get("duration", {}).get("_value"),
                 "summary_ref": node.get("summaryRef", {}).get("id", {}).get("_value")}]
    result = []
    for value in node.values():
        if isinstance(value, dict):
            result.extend(test_cases(value, target))
        elif isinstance(value, list):
            for child in value:
                if isinstance(child, dict):
                    result.extend(test_cases(child, target))
    return result


def summarize_cases(cases: list[dict], selectors: list[str]) -> dict:
    selected = [case for case in cases if not selectors or any(
        case["id"] == selector.removesuffix("()") or case["id"].startswith(selector.rstrip("/") + "/")
        for selector in selectors
    )]
    missing = [selector for selector in selectors if not any(
        case["id"] == selector.removesuffix("()") or case["id"].startswith(selector.rstrip("/") + "/")
        for case in cases
    )]
    passed = sum(case["status"] in {"Success", "Passed", "Expected Failure"} for case in selected)
    skipped = sum(case["status"] == "Skipped" for case in selected)
    failed = len(selected) - passed - skipped
    return {"passed": passed, "failed": failed, "skipped": skipped, "missing": missing, "requested": bool(selectors),
            "skipped_tests": [case["id"] for case in selected if case["status"] == "Skipped"]}


def _report_bundle_records(directory: Path, report_dir: Path, captured: list[dict]) -> list[dict]:
    if report_dir.resolve() != report_dir:
        return []
    sources = {record.get("source") for record in captured}
    records = []
    for source in sorted(report_dir.glob("*.xcresult")):
        if source.is_symlink() or not source.is_dir() or str(source) in sources:
            continue
        bundle = directory / f"{uuid.uuid4().hex}.xcresult"
        record = {"bundle": str(bundle), "arguments": [], "discovered": True}
        try:
            directory.mkdir(exist_ok=True)
            _snapshot_bundle(source, bundle)
        except (OSError, ValueError) as error:
            record["capture_error"] = f"Could not archive Xcode result bundle: {error}"
        records.append(record)
    return records


async def read_results(directory: Path, report_dir: Path | None = None) -> list[dict]:
    reports = []
    records = [json.loads(path.read_text()) for path in sorted(directory.glob("*.json"))]
    if report_dir is not None and sys.platform == "darwin":
        records.extend(await asyncio.to_thread(_report_bundle_records, directory, report_dir, records))
    for record in records:
        bundle = Path(record["bundle"])
        report = {"bundle": str(bundle)}
        try:
            if capture_error := record.get("capture_error"):
                raise ValueError(capture_error)
            if not bundle.is_dir():
                raise ValueError("Xcode did not produce a result bundle")
            root = await _object(bundle)
            cases = []
            actions = root.get("actions", {}).get("_values", [])
            for action in actions:
                reference = action.get("actionResult", {}).get("testsRef", {}).get("id", {}).get("_value")
                if reference:
                    cases.extend(test_cases(await _object(bundle, reference)))
            if record.get("discovered") and not cases and not any(
                action.get("schemeCommandName", {}).get("_value", "").lower() == "test"
                for action in actions
            ):
                continue
            selectors = []
            arguments = record["arguments"]
            for index, argument in enumerate(arguments):
                if argument.startswith("-only-testing:"):
                    selectors.append(argument.split(":", 1)[1])
                elif argument == "-only-testing" and index + 1 < len(arguments):
                    selectors.append(arguments[index + 1])
            report.update(summarize_cases(cases, selectors))
            report["failures"] = [
                {"test": issue.get("testCaseName", {}).get("_value", ""),
                 "message": issue.get("message", {}).get("_value", "")}
                for issue in root.get("issues", {}).get("testFailureSummaries", {}).get("_values", [])
            ]
            failures = {failure["test"].rstrip("()"): failure["message"] for failure in report["failures"]}
            report["cases"] = [
                {"name": case["id"], "status": (
                    "passed" if case["status"] in {"Success", "Passed", "Expected Failure"}
                    else "skipped" if case["status"] == "Skipped" else "failure"
                ), "duration": case["duration"],
                 "detail": failures.get(case["id"], failures.get(case["id"].partition("/")[2], ""))}
                for case in cases
            ]
            report["skip_reasons"] = []
            sampled = set()
            for case in cases:
                suite = case["id"].rsplit("/", 1)[0]
                if case["status"] != "Skipped" or not case.get("summary_ref") or suite in sampled or len(sampled) >= 4:
                    continue
                sampled.add(suite)
                detail = await _object(bundle, case["summary_ref"])
                notice = detail.get("skipNoticeSummary", {})
                if notice:
                    report["skip_reasons"].append({
                        "test": case["id"], "message": notice.get("message", {}).get("_value", ""),
                        "file": notice.get("fileName", {}).get("_value", ""),
                        "line": notice.get("lineNumber", {}).get("_value", ""),
                    })
        except (OSError, ValueError, TimeoutError) as error:
            report["error"] = str(error) or "xcresulttool timed out"
        reports.append(report)
    return reports


def result_summary(reports: list[dict]) -> tuple[str, bool]:
    lines, rejected = [], False
    for report in reports:
        lines.append("CARLO: Xcode result bundle: " + report["bundle"])
        if "error" in report:
            lines.append("CARLO: Could not verify Xcode test results: " + report["error"])
            rejected = True
            continue
        lines.append(f"CARLO: Xcode tests: {report['passed']} passed, {report['failed']} failed, {report['skipped']} skipped.")
        if report["skipped"]:
            lines.append("CARLO: Skipped tests did not execute their checks: " + ", ".join(report["skipped_tests"][:12]))
        if report["missing"]:
            lines.append("CARLO: Requested tests were not found: " + ", ".join(report["missing"]))
        for failure in report.get("failures", [])[:12]:
            lines.append(f"CARLO: Failed {failure['test']}: {failure['message']}")
        for notice in report.get("skip_reasons", []):
            lines.append(f"CARLO: Skipped {notice['test']}: {notice['message']} ({notice['file']}:{notice['line']})")
        rejected |= bool(report["failed"] or report["missing"] or not report["passed"]
                         or (report.get("requested") and report["skipped"]))
        if not report["passed"] and not report["failed"]:
            lines.append("CARLO: No tests executed their checks. Diagnose skipped tests or test selection; do not treat this as a passing validation.")
    return "\n".join(lines), rejected


if __name__ == "__main__":
    raise SystemExit(capture(sys.argv[1:]))
