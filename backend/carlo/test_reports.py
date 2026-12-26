"""Collect and read test evidence stored beside a task's validation log."""

import asyncio
import json
import os
import shlex
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree


IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
PROJECT_REPORT_PATH = Path(".artifacts/xcode/report")
PROJECT_REPORT_ARCHIVE = "project"


def report_environment(log: Path) -> dict[str, str]:
    directory = log.with_suffix(".report").resolve()
    directory.mkdir(exist_ok=True)
    # shortcut: one default pytest report per command; use distinct explicit JUnit paths for multiple invocations.
    pytest_options = " ".join((shlex.join(["--junitxml", str(directory / "pytest.xml")]),
                               os.environ.get("PYTEST_ADDOPTS", ""))).strip()
    return {"CARLO_TEST_REPORT_DIR": str(directory), "PYTEST_ADDOPTS": pytest_options}


def report_directory(artifact: str | None, root: Path) -> Path | None:
    if not artifact:
        return None
    log = Path(artifact)
    if log.is_symlink():
        return None
    log = log.resolve()
    directory = log.with_suffix(".report")
    if directory.resolve() == directory and directory.is_dir() and directory.is_relative_to(root):
        return directory
    return None


def screenshot_file(directory: Path, name: str) -> Path | None:
    path = directory / name
    media_type = IMAGE_TYPES.get(path.suffix.lower())
    if not media_type or not path.is_relative_to(directory) or path.resolve() != path:
        return None
    return path if _image_type(path) == media_type else None


def _image_type(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        with path.open("rb") as image:
            header = image.read(8)
    except OSError:
        return None
    if header == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def snapshot_project_report(project: Path, report: Path, started_ns: int, finished_ns: int) -> None:
    source = project.resolve() / PROJECT_REPORT_PATH
    destination = report / PROJECT_REPORT_ARCHIVE
    if source.resolve() != source or not source.is_dir() or destination.exists():
        return
    with TemporaryDirectory(prefix="project-report-", dir=report) as temporary:
        staging = Path(temporary)
        for path in sorted(source.iterdir()):
            if path.resolve() != path or not path.is_file():
                continue
            if path.suffix.lower() != ".xml" and not screenshot_file(source, path.name):
                continue
            try:
                before = path.stat()
                written_ns = max(before.st_mtime_ns, before.st_ctime_ns)
                if not started_ns <= written_ns <= finished_ns:
                    continue
                copied = staging / path.name
                shutil.copyfile(path, copied)
                after = path.stat()
                if (before.st_ino, before.st_mtime_ns, before.st_ctime_ns, before.st_size) != (
                    after.st_ino, after.st_mtime_ns, after.st_ctime_ns, after.st_size
                ):
                    copied.unlink()
            except FileNotFoundError:
                if (staging / path.name).exists():
                    (staging / path.name).unlink()
        if any(staging.iterdir()) and not destination.exists():
            try:
                staging.rename(destination)
            except OSError:
                if not destination.is_dir():
                    raise


def _read_file_reports(directory: Path, prefix: str, cases: list, screenshots: list, errors: list) -> None:
    # shortcut: resolve ancestors once so report dirs under symlinked prefixes (macOS TMPDIR) work; still reject files escaping the dir.
    root = directory.resolve()
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() == ".xml" and path.resolve().is_relative_to(root) and path.is_file():
            try:
                with path.open("rb") as report:
                    content = report.read(8_000_001)
                if len(content) > 8_000_000 or b"<!DOCTYPE" in content.upper():
                    raise ValueError("Unsupported JUnit XML")
                for case in ElementTree.fromstring(content).iter("testcase"):
                    outcome = next((child for child in case if child.tag in {"failure", "error", "skipped"}), None)
                    cases.append({
                        "name": ".".join(filter(None, (case.get("classname"), case.get("name")))),
                        "status": outcome.tag if outcome is not None else "passed",
                        "duration": case.get("time"),
                        "detail": ((outcome.get("message") or outcome.text or "")[:4000]
                                   if outcome is not None else ""),
                    })
            except (OSError, ValueError, ElementTree.ParseError):
                errors.append(prefix + path.name)
        elif screenshot_file(directory, path.name):
            screenshots.append({"file": prefix + path.name, "name": path.stem, "test": None})


def read_report(directory: Path | None) -> dict:
    cases, screenshots, errors = [], [], []
    if directory is None:
        return {"cases": cases, "screenshots": screenshots, "errors": errors}
    xcode_cases = directory / "xcode-cases.json"
    if xcode_cases.resolve() == xcode_cases and xcode_cases.is_file():
        try:
            cases.extend(json.loads(xcode_cases.read_text()))
        except (OSError, ValueError, TypeError):
            errors.append(xcode_cases.name)
    _read_file_reports(directory, "", cases, screenshots, errors)
    project = directory / PROJECT_REPORT_ARCHIVE
    if project.resolve() == project and project.is_dir():
        _read_file_reports(project, PROJECT_REPORT_ARCHIVE + "/", cases, screenshots, errors)
    for manifest in sorted(directory.glob("xcode-*/screenshots.json")):
        if manifest.resolve() != manifest:
            continue
        try:
            for entry in json.loads(manifest.read_text()):
                name = entry["file"]
                if Path(name).name == name:
                    relative = f"{manifest.parent.name}/{name}"
                    if screenshot_file(directory, relative):
                        screenshots.append({**entry, "file": relative})
        except (OSError, ValueError, TypeError, KeyError):
            errors.append(manifest.parent.name)
    return {"cases": cases, "screenshots": screenshots, "errors": errors}


async def export_xcode_attachments(results: list[dict], capture: Path, directory: Path) -> None:
    cases = [case for result in results for case in result.pop("cases", [])]
    if cases:
        (directory / "xcode-cases.json").write_text(json.dumps(cases))
    for result in results:
        bundle = Path(result["bundle"])
        if bundle.parent != capture.resolve() or bundle.resolve() != bundle or not bundle.is_dir():
            continue
        with TemporaryDirectory(prefix="xcode-export-", dir=directory) as temporary:
            staging = Path(temporary)
            try:
                process = await asyncio.create_subprocess_exec(
                    "/usr/bin/xcrun", "xcresulttool", "export", "attachments",
                    "--path", str(bundle), "--output-path", str(staging),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                )
                try:
                    await asyncio.wait_for(process.wait(), 20)
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
                manifest = staging / "manifest.json"
                if process.returncode or not manifest.is_file():
                    continue
                _save_xcode_screenshots(manifest, directory / f"xcode-{bundle.stem}")
            except (OSError, TimeoutError, ValueError, TypeError, KeyError):
                # The validation outcome comes from running the tests.
                continue


def _save_xcode_screenshots(manifest: Path, destination: Path) -> None:
    screenshots = []
    for entry in json.loads(manifest.read_text()):
        attachments = sorted(entry["attachments"], key=lambda attachment: attachment.get("timestamp") or 0)
        for attachment in attachments:
            name = attachment["exportedFileName"]
            if Path(name).name != name:
                continue
            image = manifest.parent / name
            media_type = _image_type(image) if image.resolve() == image else None
            if not media_type:
                continue
            extension = ".png" if media_type == "image/png" else ".jpg"
            filename = f"{len(screenshots) + 1}{extension}"
            destination.mkdir(exist_ok=True)
            shutil.move(image, destination / filename)
            screenshots.append({
                "file": filename,
                "name": attachment.get("suggestedHumanReadableName") or name,
                "test": entry["testIdentifier"],
            })
    if screenshots:
        (destination / "screenshots.json").write_text(json.dumps(screenshots))
