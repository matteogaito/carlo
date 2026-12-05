"""Capture each Xcode test invocation and read its structured result bundle."""

import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import uuid
from pathlib import Path


def prepare_capture(command: str, directory: Path) -> tuple[str, dict[str, str]]:
    try:
        arguments = shlex.split(command)
    except ValueError:
        return command, {}
    if not any(Path(part).name == "xcodebuild" for part in arguments):
        return command, {}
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


def capture(arguments: list[str]) -> int:
    executable = os.environ["CARLO_XCODEBUILD"]
    if not {"test", "test-without-building"}.intersection(arguments):
        return subprocess.call([executable, *arguments])
    directory = Path(os.environ["CARLO_XCODE_RESULTS"])
    identity = uuid.uuid4().hex
    bundle = directory / f"{identity}.xcresult"
    effective = []
    index = 0
    while index < len(arguments):
        if arguments[index] == "-resultBundlePath":
            if index + 1 >= len(arguments):
                return subprocess.call([executable, *arguments])
            index += 2
        else:
            effective.append(arguments[index])
            index += 1
    effective.extend(["-resultBundlePath", str(bundle)])
    record = {"bundle": str(bundle), "arguments": arguments, "effective_arguments": effective}
    (directory / f"{identity}.json").write_text(json.dumps(record))
    print("CARLO: Xcode invocation: " + shlex.join([executable, *effective]), flush=True)
    return subprocess.call([executable, *effective])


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


async def read_results(directory: Path) -> list[dict]:
    reports = []
    for path in sorted(directory.glob("*.json")):
        record = json.loads(path.read_text())
        bundle = Path(record["bundle"])
        report = {"bundle": str(bundle)}
        try:
            if not bundle.is_dir():
                raise ValueError("Xcode did not produce a result bundle")
            root = await _object(bundle)
            cases = []
            for action in root.get("actions", {}).get("_values", []):
                reference = action.get("actionResult", {}).get("testsRef", {}).get("id", {}).get("_value")
                if reference:
                    cases.extend(test_cases(await _object(bundle, reference)))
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
