from pathlib import Path
import sys
from urllib.parse import urlparse

from .config import Settings
from .macos import automation_ready, mac_checks, warnings


def validate_production_settings(settings: Settings) -> None:
    fields = {
        "CARLO_APP_ORIGIN": settings.app_origin,
        "CARLO_ARTIFACT_ROOT": settings.artifact_root,
        "CARLO_FRONTEND_DIST": settings.frontend_dist,
    }
    for name, value in fields.items():
        if any(marker in value.upper() for marker in ("CHANGE_ME", "/ABSOLUTE/", "VPN_IP_OR_HOSTNAME")):
            raise ValueError(f"{name} still contains a placeholder")

    origin = urlparse(settings.app_origin)
    if origin.scheme not in {"http", "https"} or not origin.netloc:
        raise ValueError("CARLO_APP_ORIGIN must be an absolute HTTP(S) origin")
    for name in ("artifact_root", "frontend_dist"):
        if not Path(getattr(settings, name)).is_absolute():
            raise ValueError(f"CARLO_{name.upper()} must be an absolute path")
    if not (Path(settings.frontend_dist) / "index.html").is_file():
        raise ValueError("frontend build is missing; run make build")
    if not settings.credential_encryption_key or "CHANGE_ME" in settings.credential_encryption_key:
        raise ValueError("CARLO_CREDENTIAL_ENCRYPTION_KEY is not configured")
    if not settings.diagnostics_token or "CHANGE_ME" in settings.diagnostics_token:
        raise ValueError("CARLO_DIAGNOSTICS_TOKEN is not configured")


def report_macos_ui_automation() -> bool:
    if sys.platform != "darwin":
        return True
    ready = automation_ready()
    if ready:
        print("macOS UI automation: password authentication is not required.")
    elif ready is False:
        print("WARNING: macOS UI tests require interactive authentication in this execution context.")
    else:
        print("WARNING: Could not verify macOS UI automation authentication.")
    if not ready:
        print("Before unattended UI tests, check /usr/bin/automationmodetool in CARLO's graphical session.")
        print("An administrator can opt this Mac in once (device-wide):")
        print("  sudo /usr/bin/automationmodetool enable-automationmode-without-authentication")
    print(f"macOS runtime: {Path(sys.executable).resolve()}")
    print("Manual checks: App Management for this runtime, XCTest Accessibility, and signing-key keychain access.")
    print("Setup: docs/operations.md → macOS permissions for app builds and UI tests.")
    return bool(ready)


def report_mac_checks() -> bool:
    checks = mac_checks()
    labels = {True: "OK", False: "missing", None: "unknown"}
    for name, ready in checks.items():
        print(f"{name}: {labels[ready]}")
    if checks:
        print(f"macOS runtime: {Path(sys.executable).resolve()}")
        print("Check Accessibility in the real XCTest runner. Signing key and App Management access are project-specific.")
    if message := warnings(checks):
        print(message)
        return False
    return True


def main() -> None:
    validate_production_settings(Settings.from_env())
    print("Production configuration is valid")
    report_macos_ui_automation()


if __name__ == "__main__":
    main()
