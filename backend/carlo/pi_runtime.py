import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .agent_activity import configuration_id, public_metadata
from .config import Settings
from .provider import PiProvider, ResolvedModel, ResolvedPiPackage

_SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9_.-]{1,200}\Z")


def managed_pi_provider(settings: Settings, *, session_directory: str = "pi-sessions") -> PiProvider:
    artifacts = Path(settings.artifact_root).resolve()
    resources = artifacts / "pi-resources"
    return PiProvider(
        settings.pi_executable,
        artifacts / session_directory,
        runtime_builder=PiRuntimeSnapshotBuilder(artifacts / "pi-runtime"),
        resource_root=resources,
        managed_skills={"frontend-design": "skills/frontend-design"},
        resource_manifest=resources / "revisions.json",
        debug=settings.log_level == "DEBUG",
        idle_timeout_seconds=settings.pi_idle_timeout_seconds,
    )


def _xcode_sandbox_paths(project: Path | None) -> tuple[list[str], list[str]]:
    if project is None or sys.platform != "darwin":
        return [], []
    root = project.resolve(strict=True)
    if not any(root.glob("*.xcodeproj")) and not any(root.glob("*.xcworkspace")):
        return [], []

    home = Path.home()
    developer = home / "Library" / "Developer"
    logs = home / "Library" / "Logs" / "CoreSimulator"
    return (
        [
            "/Applications/Xcode.app",
            str(developer),
            str(logs),
        ],
        [
            str(developer / "Xcode" / "DerivedData"),
            str(developer / "CoreSimulator"),
            str(logs),
        ],
    )


def runtime_context_window(
    context_window: int, max_tokens: int, percent: int = 100
) -> int:
    return max(max_tokens + 1, int(context_window * percent / 100))


@dataclass(frozen=True, slots=True)
class PiRuntimeSnapshot:
    agent_dir: Path
    model_pattern: str
    environment: dict[str, str]
    manifest: dict[str, Any]
    packages: tuple[ResolvedPiPackage, ...]


class PiRuntimeSnapshotBuilder:
    def __init__(self, root: Path) -> None:
        self.root = root

    def materialize(
        self,
        session_id: str,
        model: ResolvedModel,
        packages: tuple[ResolvedPiPackage, ...] = (),
        project: Path | None = None,
        read_paths: tuple[Path, ...] = (),
        *,
        execution_configuration: dict[str, Any] | None = None,
    ) -> PiRuntimeSnapshot:
        if not _SAFE_SESSION_ID.fullmatch(session_id):
            raise ValueError("invalid Pi session ID")
        if self.root.is_symlink():
            raise ValueError("Pi runtime root must not be a symlink")
        self.root.mkdir(parents=True, exist_ok=True)
        agent_dir = self.root / session_id
        if agent_dir.is_symlink():
            raise ValueError("Pi runtime session must not be a symlink")
        agent_dir.mkdir(exist_ok=True)
        if model.billing_mode == "subscription":
            agent_dir.chmod(0o700)
            shared_auth = Path(model.credential_path or "")
            if not shared_auth.is_absolute() or shared_auth.is_symlink() or not shared_auth.is_file():
                raise ValueError("subscription credential store is unavailable; reconnect in Settings")
            if shared_auth.stat().st_mode & 0o077:
                raise ValueError("subscription credential store must be private (0600)")
            auth_link = agent_dir / "auth.json"
            if auth_link.is_symlink():
                if auth_link.resolve() != shared_auth.resolve():
                    raise ValueError("subscription account changed for this session; start a new job")
            elif auth_link.exists():
                raise ValueError("unexpected session credential file")
            else:
                # Pi locks the resolved file, so concurrent jobs serialize rotating-token renewal.
                auth_link.symlink_to(shared_auth)

        manifest_path = agent_dir / "manifest.json"
        previous = None
        if manifest_path.is_file():
            previous = json.loads(manifest_path.read_text())
            if execution_configuration is not None and "configuration" not in previous:
                raise ValueError(
                    "legacy Pi session lacks execution profile configuration; "
                    "a new job/session is required"
                )
            if "configuration" in previous and (
                execution_configuration is None
                or previous["configuration_id"] != configuration_id(execution_configuration)
            ):
                raise ValueError(
                    "execution profile changed for existing Pi session; "
                    "a new job/session is required"
                )
            previous_packages = tuple(
                ResolvedPiPackage(
                    int(item["id"]),
                    str(item["identity"]),
                    str(item["source"]),
                    str(item["version"]),
                    str(item["artifact_path"]),
                    dict(item.get("resources") or {}),
                )
                for item in previous.get("packages", [])
            )
            if execution_configuration is None:
                current_sandbox = tuple(
                    package for package in packages if package.identity == "npm:pi-sandbox"
                )
                if current_sandbox:
                    packages = tuple(
                        package
                        for package in previous_packages
                        if package.identity != "npm:pi-sandbox"
                    ) + current_sandbox
                else:
                    packages = previous_packages

        input_modalities = list(model.input_modalities)
        if (
            model.base_url.rstrip("/") == "https://api.openai.com/v1"
            and model.external_id.startswith(("gpt-4", "gpt-5"))
            and "image" not in input_modalities
        ):
            input_modalities.append("image")
        environment = (
            {"CARLO_PI_MODEL_API_KEY": model.api_key or "carlo-keyless"}
            if model.billing_mode != "subscription" and (model.api_key or execution_configuration is not None) else {}
        )
        project_path = str(project.resolve(strict=True)) if project else "."
        xcode_read_paths, xcode_write_paths = _xcode_sandbox_paths(project)
        model_configuration = (execution_configuration or {}).get("model") or {}
        manifest = public_metadata({
            "model_provider_id": model.model_provider_id,
            "available_model_id": model.available_model_id,
            "provider": model.provider_slug,
            "model": model.external_id,
            "display_name": model.display_name,
            "base_url": model_configuration.get("base_url", model.base_url),
            "api": model.api,
            "compatibility": model_configuration.get("compatibility", model.compatibility),
            "reasoning": model.reasoning,
            "sampling_params": model_configuration.get("sampling_params", model.sampling_params),
            "input_modalities": input_modalities,
            "pricing": model_configuration.get("pricing", model.pricing),
            "pricing_source": model.pricing_source,
            "context_window": model.context_window,
            "context_window_percent": model.context_window_percent,
            "max_tokens": model.max_tokens,
            "compaction": {
                "enabled": model.compaction_enabled,
                "reserve_tokens": model.reserve_tokens,
                "keep_recent_tokens": model.keep_recent_tokens,
            },
            "packages": [
                {
                    "id": package.package_id,
                    "identity": package.identity,
                    "source": package.source,
                    "version": package.version,
                    "artifact_path": package.artifact_path,
                    "resources": package.resources,
                }
                for package in packages
            ],
        })
        if execution_configuration is not None:
            manifest["configuration"] = json.loads(json.dumps(execution_configuration))
            manifest["configuration_id"] = configuration_id(execution_configuration)
            manifest["runtime_resources"] = {
                "project": project_path,
                "read_paths": [str(path.resolve()) for path in read_paths],
                "xcode": bool(xcode_read_paths),
            }
        else:
            manifest["legacy"] = True
        if previous is not None and execution_configuration is not None:
            if previous != manifest or any(
                not (agent_dir / filename).is_file()
                for filename in (
                    "models.json", "settings.json", "sandbox.json",
                    *(("bin/carlo-command-runner.py",) if project is not None else ()),
                    *(("bin/xcodebuild",) if xcode_read_paths else ()),
                )
            ):
                raise ValueError(
                    "execution profile or runtime resources changed for existing Pi session; "
                    "a new job/session is required"
                )
            command_runner = agent_dir / "bin" / "carlo-command-runner.py"
            if command_runner.is_file() and project is not None:
                environment["CARLO_COMMAND_RUNNER"] = str(command_runner)
                environment["CARLO_COMMAND_WATCHDOG_EVENTS"] = str(
                    project.resolve() / ".carlo" / "command-watchdog" / f"{session_id}.jsonl"
                )
            xcodebuild = agent_dir / "bin" / "xcodebuild"
            if xcodebuild.is_file():
                environment["PATH"] = f"{xcodebuild.parent}{os.pathsep}{os.environ.get('PATH', '')}"
            return PiRuntimeSnapshot(
                agent_dir, f"{model.provider_slug}/{model.external_id}", environment,
                previous, previous_packages,
            )
        self._write_json(
            agent_dir / "models.json",
            {
                "providers": {
                    model.provider_slug: {
                        "baseUrl": model.base_url,
                        "api": model.api,
                        **({} if model.billing_mode == "subscription" else {"apiKey": "$CARLO_PI_MODEL_API_KEY"
                        if model.api_key or execution_configuration is not None
                        else "carlo-keyless"}),
                        "compat": model.compatibility,
                        "models": [
                            {
                                "id": model.external_id,
                                "name": model.display_name,
                                "input": input_modalities,
                                "reasoning": model.reasoning,
                                "contextWindow": runtime_context_window(
                                    model.context_window,
                                    model.max_tokens,
                                    model.context_window_percent,
                                ),
                                "maxTokens": model.max_tokens,
                                **(
                                    {"samplingParams": model.sampling_params}
                                    if model.sampling_params is not None
                                    else {}
                                ),
                                "cost": model.pricing if model.pricing is not None else {
                                    "input": 0,
                                    "output": 0,
                                    "cacheRead": 0,
                                    "cacheWrite": 0,
                                },
                            }
                        ],
                    }
                }
            },
        )
        self._write_json(
            agent_dir / "settings.json",
            {
                "compaction": {
                    "enabled": model.compaction_enabled,
                    "reserveTokens": model.reserve_tokens,
                    "keepRecentTokens": model.keep_recent_tokens,
                }
            },
        )
        gitconfig_paths = [str(Path.home() / ".gitconfig")] if project else []
        temporary_paths = [str(Path(tempfile.gettempdir()).resolve())] if project else []
        command_bin: Path | None = None
        if project is not None:
            command_bin = agent_dir / "bin"
            command_bin.mkdir(exist_ok=True)
            command_runner = command_bin / "carlo-command-runner.py"
            command_runner.write_text((Path(__file__).resolve().parents[2] / "scripts" / "carlo-command-runner.py").read_text())
            environment["CARLO_COMMAND_RUNNER"] = str(command_runner)
            environment["CARLO_COMMAND_WATCHDOG_EVENTS"] = str(project.resolve() / ".carlo" / "command-watchdog" / f"{session_id}.jsonl")
        xcode_bin: Path | None = None
        if xcode_read_paths:
            xcode_bin = agent_dir / "bin"
            xcode_bin.mkdir(exist_ok=True)
            xcodebuild = xcode_bin / "xcodebuild"
            xcodebuild.write_text(
                "#!/bin/sh\n"
                "mkdir -p \"$PWD/.carlo/xcode-cache/clang\" "
                "\"$PWD/.carlo/xcode-cache/swift\" \"$PWD/.carlo/tmp\"\n"
                "export CLANG_MODULE_CACHE_PATH=\"$PWD/.carlo/xcode-cache/clang\"\n"
                "export SWIFT_MODULE_CACHE_PATH=\"$PWD/.carlo/xcode-cache/swift\"\n"
                "export TMPDIR=\"$PWD/.carlo/tmp\"\n"
                "exec /usr/bin/xcodebuild \"$@\" "
                "'OTHER_SWIFT_FLAGS=$(inherited) -disable-sandbox'\n"
            )
            xcodebuild.chmod(0o755)
            environment["PATH"] = f"{xcode_bin}{os.pathsep}{os.environ.get('PATH', '')}"
        self._write_json(
            agent_dir / "sandbox.json",
            {
                "enabled": True,
                "sandboxUserShell": True,
                "permissionPromptTimeoutSeconds": 1,
                "allowBrowserProcess": False,
                **({"allowPty": True} if xcode_read_paths else {}),
                "network": {
                    "allowedDomains": ["*"],
                    "deniedDomains": [],
                    **(
                        {"allowMachLookup": ["com.apple.testmanagerd.control"]}
                        if xcode_read_paths
                        else {}
                    ),
                },
                "filesystem": {
                    "denyRead": [
                        "/Users",
                        "/home",
                        "/tmp",
                        "/private/tmp",
                        "/Volumes",
                        "/usr/local/var/carlo",
                        str(self.root.parent / "pi-subscriptions"),
                        *([str(Path(model.credential_path).parent.parent)] if model.credential_path else []),
                    ],
                    "allowRead": [
                        project_path,
                        *gitconfig_paths,
                        *xcode_read_paths,
                        *([str(command_bin)] if command_bin else []),
                        *(str(path.resolve()) for path in read_paths),
                        *(str(Path(package.artifact_path).resolve()) for package in packages),
                    ],
                    "allowWrite": [project_path, *temporary_paths, *xcode_write_paths],
                    "denyWrite": [".pi/sandbox.json", str(self.root.parent / "pi-subscriptions"),
                                  *([str(Path(model.credential_path).parent.parent)] if model.credential_path else [])],
                },
            },
        )
        self._write_json(agent_dir / "manifest.json", manifest)
        return PiRuntimeSnapshot(
            agent_dir=agent_dir,
            model_pattern=f"{model.provider_slug}/{model.external_id}",
            environment=environment,
            manifest=manifest,
            packages=packages,
        )

    def cleanup_temporary_files(self) -> None:
        if self.root.is_symlink():
            raise ValueError("Pi runtime root must not be a symlink")
        if not self.root.exists():
            return
        for path in self.root.glob(".tmp-*"):
            if path.is_file() or path.is_symlink():
                path.unlink()

    @staticmethod
    def _write_json(path: Path, value: dict[str, Any]) -> None:
        temporary = path.with_name(f".tmp-{path.name}-{os.getpid()}")
        temporary.write_text(json.dumps(value, indent=2) + "\n")
        os.replace(temporary, path)
