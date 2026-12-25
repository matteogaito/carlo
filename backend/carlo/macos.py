"""Non-interactive checks in the identity and login session of the worker."""

import ctypes
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from .test_reports import screenshot_file


class InterventionRequired(RuntimeError):
    """Stop this task until the operator explicitly retries it."""


def _query(*command: str) -> str:
    try:
        result = subprocess.run(list(command), stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, errors="replace", timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def automation_ready() -> bool | None:
    status = _query("/usr/bin/automationmodetool")
    if "DOES NOT REQUIRE user authentication" in status:
        return True
    if "requires user authentication" in status:
        return False
    return None


def _owns_console() -> bool | None:
    try:
        return Path("/dev/console").stat().st_uid == os.getuid() != 0
    except OSError:
        return None


def screen_capture_ready() -> bool:
    try:
        core = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        check = core.CGPreflightScreenCaptureAccess
        check.restype = ctypes.c_bool
        return check()
    except (OSError, AttributeError):
        return False


def capture_desktop(directory: Path) -> dict[str, str]:
    """Capture only the worker's own main display, without requesting permission."""
    if sys.platform != "darwin":
        return {"capture_error": "unsupported"}
    if not _owns_console():
        return {"capture_error": "console"}
    if not screen_capture_ready():
        return {"capture_error": "permission"}
    image = directory / f"{uuid4().hex}.png"
    try:
        if directory.resolve() != directory:
            return {"capture_error": "failed"}
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        result = subprocess.run(
            ["/usr/sbin/screencapture", "-x", "-m", "-t", "png", str(image)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=4,
        )
        if result.returncode == 0 and screenshot_file(directory, image.name) and _owns_console():
            image.chmod(0o600)
            return {"screenshot": image.name}
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        pass
    try:
        if directory.resolve() == directory:
            image.unlink(missing_ok=True)
    except (OSError, RuntimeError):
        pass
    return {"capture_error": "failed"}


def mac_checks() -> dict[str, bool | None]:
    if sys.platform != "darwin":
        return {}
    groups = _query("/usr/bin/id", "-Gn").split()
    mode = _query("/usr/sbin/DevToolsSecurity", "-status").lower()
    developer_dir = os.environ.get("DEVELOPER_DIR") or _query("/usr/bin/xcode-select", "-p")
    if developer_dir.endswith(".app"):
        developer_dir += "/Contents/Developer"
    return {
        "xcode": os.access(Path(developer_dir) / "usr/bin/xcodebuild", os.X_OK) if developer_dir else None,
        "console": _owns_console(),
        "developer_mode": True if "currently enabled" in mode else False if "currently disabled" in mode else None,
        "developer_group": bool({"_developer", "admin"}.intersection(groups)) if groups else None,
        "automation": automation_ready(),
    }


REMEDIES = {
    "xcode": "Check the selected Xcode installation.",
    "console": "Open the Mac desktop as the worker user.",
    "developer_mode": "Ask an administrator to check Developer Mode.",
    "developer_group": "Check the worker user's _developer membership.",
    "automation": "Check unattended XCTest authentication with automationmodetool.",
}


def warnings(checks: dict[str, bool | None]) -> str:
    return " ".join(REMEDIES[name] for name, ready in checks.items() if ready is not True)


def check_ui_result(reports: list[dict]) -> None:
    for report in reports:
        for reason in report.get("skip_reasons") or []:
            message = str(reason.get("message", "")).lower()
            if "accessibility not trusted" in message:
                raise InterventionRequired("Check Accessibility for the XCTest runner in System Settings → Privacy & Security on the Mac.")
            if "developer mode disabled" in message:
                raise InterventionRequired(REMEDIES["developer_mode"])
            if "ui automation unavailable" in message:
                raise InterventionRequired(REMEDIES["automation"])
