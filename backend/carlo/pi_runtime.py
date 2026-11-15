import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .provider import ResolvedModel, ResolvedPiPackage

_SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9_.-]{1,200}\Z")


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

        manifest_path = agent_dir / "manifest.json"
        if manifest_path.is_file():
            previous = json.loads(manifest_path.read_text())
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

        manifest = {
            "model_provider_id": model.model_provider_id,
            "available_model_id": model.available_model_id,
            "provider": model.provider_slug,
            "model": model.external_id,
            "context_window": model.context_window,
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
        }
        input_modalities = list(model.input_modalities)
        if (
            model.base_url.rstrip("/") == "https://api.openai.com/v1"
            and model.external_id.startswith(("gpt-4", "gpt-5"))
            and "image" not in input_modalities
        ):
            input_modalities.append("image")
        self._write_json(
            agent_dir / "models.json",
            {
                "providers": {
                    model.provider_slug: {
                        "baseUrl": model.base_url,
                        "api": model.api,
                        "apiKey": "$CARLO_PI_MODEL_API_KEY"
                        if model.api_key
                        else "carlo-keyless",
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
        project_path = str(project.resolve(strict=True)) if project else "."
        gitconfig_paths = [str(Path.home() / ".gitconfig")] if project else []
        temporary_paths = [str(Path(tempfile.gettempdir()).resolve())] if project else []
        xcode_read_paths, xcode_write_paths = _xcode_sandbox_paths(project)
        environment = (
            {"CARLO_PI_MODEL_API_KEY": model.api_key} if model.api_key else {}
        )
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
                    "denyWrite": [".pi/sandbox.json"],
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
