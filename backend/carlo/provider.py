import asyncio
import json
import logging
import os
import re
import shlex
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .maintenance import pi_process_lock
from .execution_telemetry import ToolBudgetExceeded
from .model_usage import model_usage_event
from .agent_activity import agent_selection

PI_JSON_EVENT_LIMIT = 4 * 1024 * 1024
PI_RPC_JSON_EVENT_LIMIT = 8 * 1024 * 1024
PI_RPC_STDERR_LIMIT = 64 * 1024
GIT_REVISION = re.compile(r"[0-9a-f]{40}\Z")
logger = logging.getLogger("carlo.provider")


class ProviderError(RuntimeError):
    pass


class ContextLimitError(ProviderError):
    pass


class OutputLimitError(ProviderError):
    pass


AgentEventHandler = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ResolvedModel:
    model_provider_id: int
    available_model_id: int
    provider_slug: str
    base_url: str
    api: str
    external_id: str
    display_name: str
    api_key: str | None
    compatibility: dict[str, Any]
    input_modalities: tuple[str, ...]
    reasoning: bool
    context_window: int
    max_tokens: int
    compaction_enabled: bool
    reserve_tokens: int
    keep_recent_tokens: int
    context_window_percent: int = 100
    sampling_params: dict[str, Any] | None = None
    pricing: dict[str, Any] | None = None
    pricing_source: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedPiPackage:
    package_id: int
    identity: str
    source: str
    version: str
    artifact_path: str
    resources: dict[str, list[str]]


@dataclass(frozen=True, slots=True)
class AgentProfile:
    name: str
    model: str | None
    effort: str | None
    tools: tuple[str, ...]
    skills: tuple[str, ...]
    resolved_model: ResolvedModel | None = None
    packages: tuple[ResolvedPiPackage | str, ...] = ()
    profile_id: int | None = None


@dataclass(frozen=True, slots=True)
class AgentResult:
    session_id: str
    output: str
    events: tuple[dict[str, Any], ...]
    exit_code: int
    used_skills: tuple[str, ...] = ()
    resource_revisions: dict[str, str] = field(default_factory=dict)
    loaded_packages: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ConversationEvent:
    type: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ConversationState:
    session_id: str
    session_file: str | None
    is_streaming: bool
    context_percent: float | None
    raw: dict[str, Any]


class ConversationSession(Protocol):
    session_id: str

    async def prompt(
        self, message: str, *, images: tuple[dict[str, str], ...] = ()
    ) -> AsyncIterator[ConversationEvent]: ...

    async def abort(self) -> None: ...

    async def get_state(self) -> ConversationState: ...

    async def get_entries(
        self, since: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None]: ...

    async def compact(self, instructions: str) -> str: ...

    async def close(self) -> None: ...


class CodingAgentProvider(Protocol):
    async def run(
        self,
        profile: AgentProfile,
        instruction: str,
        cwd: str,
        session_id: str,
        on_event: AgentEventHandler | None = None,
    ) -> AgentResult: ...

    async def open_conversation(
        self,
        profile: AgentProfile,
        cwd: str,
        session_id: str,
        *,
        extensions: tuple[Path, ...] = (),
        environment: dict[str, str] | None = None,
        sandbox_read_paths: tuple[Path, ...] = (),
    ) -> ConversationSession: ...

    async def stop(self, session_id: str) -> None: ...

    def status(self, session_id: str) -> str: ...


class PiProvider:
    def __init__(
        self,
        executable: str,
        session_dir: Path,
        skill_root: Path | None = None,
        runtime_builder: Any | None = None,
        resource_root: Path | None = None,
        managed_packages: tuple[str, ...] = (),
        managed_skills: dict[str, str] | None = None,
        resource_manifest: Path | None = None,
        debug: bool = False,
        idle_timeout_seconds: float = 600,
        process_stop_grace_seconds: float = 5,
    ) -> None:
        self.executable = executable
        self.session_dir = session_dir
        self.skill_root = skill_root or Path(__file__).resolve().parents[2] / "skills"
        self.runtime_builder = runtime_builder
        self.resource_root = resource_root
        self.managed_packages = managed_packages
        self.managed_skills = managed_skills or {}
        self.resource_manifest = resource_manifest
        self.debug = debug
        self.idle_timeout_seconds = idle_timeout_seconds
        self.process_stop_grace_seconds = process_stop_grace_seconds
        self.lock_path = self.session_dir.parent / "pi-runtime.lock"
        self._processes: dict[str, asyncio.subprocess.Process] = {}

    async def open_conversation(
        self,
        profile: AgentProfile,
        cwd: str,
        session_id: str,
        *,
        extensions: tuple[Path, ...] = (),
        environment: dict[str, str] | None = None,
        sandbox_read_paths: tuple[Path, ...] = (),
    ) -> ConversationSession:
        cwd = self._project_boundary(cwd)
        if self.status(session_id) == "running":
            raise ProviderError(f"session is already running: {session_id}")
        self.session_dir.mkdir(parents=True, exist_ok=True)
        package_paths, external_skills, _ = self._resource_snapshot()
        model, runtime_environment, runtime_packages = self._runtime(
            profile, session_id, cwd, sandbox_read_paths, external_skills
        )
        self._require_sandbox_rg(runtime_packages)
        command = [
            self.executable,
            "--no-skills",
            *self._package_arguments(runtime_packages, package_paths),
            "--mode",
            "rpc",
            "--approve",
            "--session-id",
            session_id,
            "--session-dir",
            str(self.session_dir),
            *self._profile_arguments(profile, model, external_skills),
        ]
        for extension in extensions:
            command.extend(("--extension", str(extension)))
        if self.debug:
            logger.debug(
                "Pi debug RPC launch session=%s cwd=%s command=%s",
                session_id,
                cwd,
                shlex.join(command),
            )
        async with pi_process_lock(self.lock_path, exclusive=False):
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=PI_RPC_JSON_EVENT_LIMIT,
                env={
                    **os.environ,
                    **(environment or {}),
                    **runtime_environment,
                },
            )
        self._processes[session_id] = process
        return PiRpcSession(
            session_id,
            process,
            lambda: self._processes.pop(session_id, None),
            profile,
        )

    async def run(
        self,
        profile: AgentProfile,
        instruction: str,
        cwd: str,
        session_id: str,
        on_event: AgentEventHandler | None = None,
        *,
        max_tool_calls: int | None = None,
        request_diagnostics: bool = False,
    ) -> AgentResult:
        cwd = self._project_boundary(cwd)
        self.session_dir.mkdir(parents=True, exist_ok=True)
        package_paths, external_skills, resource_revisions = self._resource_snapshot()
        model, runtime_environment, runtime_packages = self._runtime(
            profile, session_id, cwd, external_skills=external_skills
        )
        self._require_sandbox_rg(runtime_packages)
        base_command = [
            self.executable,
            "--no-skills",
            *self._package_arguments(runtime_packages, package_paths),
            "--mode",
            "json",
            "--print",
            "--approve",
            "--session-id",
            session_id,
            "--session-dir",
            str(self.session_dir),
        ]
        base_command.extend(self._profile_arguments(profile, model, external_skills))
        base_command.extend(("--extension", str(Path(__file__).resolve().parents[2] / "extensions" / "carlo-execution-guard.mjs")))
        if max_tool_calls is not None:
            if max_tool_calls < 1:
                raise ValueError("max_tool_calls must be positive")
        if self.debug:
            self._write_debug_replay(
                session_id,
                cwd,
                [*base_command, instruction],
                instruction,
                runtime_environment,
            )

        events: list[dict[str, Any]] = []
        if on_event:
            await on_event({"type": "agent.selected", "payload": agent_selection(profile, session_id)})
        prompt = instruction
        tool_calls_consumed = 0
        for retry in range(2):
            if max_tool_calls is not None and tool_calls_consumed >= max_tool_calls:
                raise ToolBudgetExceeded(f"tool-call budget exceeded ({max_tool_calls})")
            async with pi_process_lock(self.lock_path, exclusive=False):
                process = await asyncio.create_subprocess_exec(
                    *base_command,
                    prompt,
                    cwd=cwd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=PI_JSON_EVENT_LIMIT,
                    env={
                        **os.environ,
                        **runtime_environment,
                        **({"CARLO_MAX_TOOL_CALLS": str(max_tool_calls - tool_calls_consumed)} if max_tool_calls is not None else {}),
                        **({"CARLO_PI_REQUEST_DIAGNOSTICS": "true"} if request_diagnostics else {}),
                    },
                )
                self._processes[session_id] = process
                stderr_task = asyncio.create_task(process.stderr.read())
                command_watcher = asyncio.create_task(self._watch_command_events(
                    Path(runtime_environment["CARLO_COMMAND_WATCHDOG_EVENTS"]), Path(cwd), process, on_event,
                )) if runtime_environment.get("CARLO_COMMAND_WATCHDOG_EVENTS") and on_event else None
                attempt_events: list[dict[str, Any]] = []
                try:
                    while True:
                        try:
                            line = await asyncio.wait_for(
                                process.stdout.readline(),
                                timeout=self.idle_timeout_seconds,
                            )
                        except TimeoutError as error:
                            raise ProviderError(
                                f"Pi produced no events for {self.idle_timeout_seconds:g}s"
                            ) from error
                        except ValueError as error:
                            raise ProviderError(
                                "Pi emitted a JSON event larger than 4 MiB"
                            ) from error
                        if not line:
                            break
                        try:
                            event = json.loads(line)
                        except (json.JSONDecodeError, UnicodeDecodeError) as error:
                            raise ProviderError("Pi returned malformed JSON events") from error
                        if not isinstance(event, dict):
                            raise ProviderError("Pi returned a non-object JSON event")
                        attempt_events.append(event)
                        if event.get("type") == "tool_execution_start":
                            tool_calls_consumed += 1
                        if on_event:
                            usage_event = model_usage_event(profile, session_id, event)
                            if usage_event is not None:
                                await on_event(usage_event)
                            await on_event(event)
                    await process.wait()
                except BaseException:
                    await self._terminate(process)
                    raise
                finally:
                    self._processes.pop(session_id, None)
                    if command_watcher:
                        await asyncio.gather(command_watcher, return_exceptions=True)
                    stderr = await stderr_task

            if request_diagnostics:
                for line in stderr.decode(errors="replace").splitlines():
                    if line.startswith("CARLO_PI_REQUEST_DIAGNOSTIC "):
                        logger.info("Pi request session=%s %s", session_id, line.removeprefix("CARLO_PI_REQUEST_DIAGNOSTIC "))
            if b"CARLO_TOOL_BUDGET_EXCEEDED" in stderr:
                raise ToolBudgetExceeded(f"tool-call budget exceeded ({max_tool_calls})")

            if process.returncode:
                raise ProviderError(stderr.decode(errors="replace").strip())
            events.extend(attempt_events)
            try:
                output = _final_output(tuple(attempt_events))
            except (ContextLimitError, OutputLimitError) as error:
                if retry:
                    raise
                if isinstance(error, OutputLimitError):
                    prompt = (
                        "Your last response was truncated at the model output token limit. "
                        "The task is not complete. Continue in this same session from the "
                        "current project state and prior tool results; do not repeat completed actions. "
                        "Use smaller tool calls and concise responses. Finish the requested work "
                        "and its required checks before reporting completion. If a structured "
                        "result is required, return the complete result, not only a fragment."
                    )
                    event = {
                        "type": "output_limit_retry",
                        "output": "Model output token limit reached; continuing the incomplete task in the same Pi session",
                    }
                else:
                    prompt = "Continue from the compacted session and finish the current task."
                    event = {
                        "type": "context_compaction_retry",
                        "output": "Resuming compacted Pi session",
                    }
                events.append(event)
                if on_event:
                    await on_event(event)
                continue
            break

        event_tuple = tuple(events)
        loaded_packages = {
            package.identity: package.version
            for package in runtime_packages
            if isinstance(package, ResolvedPiPackage)
        }
        return AgentResult(
            session_id=session_id,
            output=output,
            events=event_tuple,
            exit_code=process.returncode or 0,
            used_skills=_used_skills(instruction, event_tuple),
            resource_revisions={
                **loaded_packages,
                **{
                    name: revision
                    for name, revision in resource_revisions.items()
                    if name in profile.packages or name in profile.skills
                },
            },
            loaded_packages=loaded_packages,
        )

    @staticmethod
    def _project_boundary(cwd: str) -> str:
        project = Path(cwd).resolve(strict=True)
        if not project.is_dir():
            raise ProviderError("Pi project boundary must be a directory")
        if (project / ".pi" / "sandbox.json").exists():
            raise ProviderError("project-local Pi sandbox configuration is forbidden")
        return str(project)

    async def stop(self, session_id: str) -> None:
        process = self._processes.get(session_id)
        if process:
            await self._terminate(process)

    async def stop_tasks(self, task_ids: tuple[str, ...]) -> None:
        prefixes = tuple(f"{task_id}-" for task_id in task_ids)
        await asyncio.gather(*(
            self.stop(session_id)
            for session_id in tuple(self._processes)
            if session_id.startswith(prefixes)
        ))

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            process.terminate()
        except ProcessLookupError:
            await process.wait()
            return
        try:
            await asyncio.wait_for(
                process.wait(), timeout=self.process_stop_grace_seconds
            )
        except TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()

    def status(self, session_id: str) -> str:
        process = self._processes.get(session_id)
        return "running" if process and process.returncode is None else "idle"

    async def _watch_command_events(self, path, project, process, on_event) -> None:
        offset = 0
        active: set[int] = set()
        shutdown_deadline = None
        while True:
            if not path.resolve().is_relative_to(project.resolve()):
                return
            if path.is_file():
                with path.open("rb") as events:
                    events.seek(offset)
                    for _ in range(128):
                        line = events.readline(16384)
                        if not line or not line.endswith(b"\n") and len(line) < 16384:
                            break
                        offset = events.tell()
                        try:
                            event = json.loads(line)
                        except (ValueError, UnicodeError):
                            continue
                        if not isinstance(event, dict) or event.get("owner_pid") != process.pid:
                            continue
                        kind, pid = event.get("kind"), event.get("pid")
                        if kind not in {"started", "finished", "timed_out", "interrupted"} or not isinstance(pid, int) or pid < 1:
                            continue
                        active.add(pid) if kind == "started" else active.discard(pid)
                        await on_event({"type": "command_watchdog", **event})
            if process.returncode is not None:
                if not active:
                    return
                shutdown_deadline = shutdown_deadline or asyncio.get_running_loop().time() + 7
                if asyncio.get_running_loop().time() >= shutdown_deadline:
                    return
            await asyncio.sleep(0.25)

    def _runtime(
        self,
        profile: AgentProfile,
        session_id: str,
        cwd: str,
        read_paths: tuple[Path, ...] = (),
        external_skills: dict[str, Path] | None = None,
    ) -> tuple[str | None, dict[str, str], tuple[ResolvedPiPackage | str, ...]]:
        if not profile.resolved_model or not self.runtime_builder:
            return profile.model, {}, profile.packages
        skill_paths = tuple(
            resolved
            for skill in profile.skills
            if (
                resolved := (external_skills or {}).get(skill)
                or self.skill_root / skill
            ).is_dir()
        )
        snapshot = self.runtime_builder.materialize(
            session_id,
            profile.resolved_model,
            tuple(
                package
                for package in profile.packages
                if isinstance(package, ResolvedPiPackage)
            ),
            project=Path(cwd),
            read_paths=(*read_paths, *skill_paths),
        )
        return snapshot.model_pattern, {
            **snapshot.environment,
            "PI_CODING_AGENT_DIR": str(snapshot.agent_dir),
        }, snapshot.packages

    @staticmethod
    def _require_sandbox_rg(packages: tuple[ResolvedPiPackage | str, ...]) -> None:
        if any(
            isinstance(package, ResolvedPiPackage) and package.identity == "npm:pi-sandbox"
            for package in packages
        ) and shutil.which("rg") is None:
            raise ProviderError("pi-sandbox requires rg on PATH")

    def _write_debug_replay(
        self,
        session_id: str,
        cwd: str,
        command: list[str],
        instruction: str,
        environment: dict[str, str],
    ) -> None:
        debug_dir = Path(
            environment.get(
                "PI_CODING_AGENT_DIR", str(self.session_dir / f"{session_id}-debug")
            )
        )
        debug_dir.mkdir(parents=True, exist_ok=True)
        instruction_path = debug_dir / "instruction.md"
        instruction_path.write_text(instruction)
        replay_path = debug_dir / "replay.sh"
        key_guard = (
            ': "${CARLO_PI_MODEL_API_KEY:?Export CARLO_PI_MODEL_API_KEY before replay}"\n'
            if "CARLO_PI_MODEL_API_KEY" in environment
            else ""
        )
        replay_path.write_text(
            "#!/bin/sh\nset -eu\n"
            f"cd {shlex.quote(cwd)}\n"
            f"export PI_CODING_AGENT_DIR={shlex.quote(str(debug_dir))}\n"
            f"{key_guard}"
            f"exec {shlex.join(command[:-1])} "
            f'"$(cat {shlex.quote(str(instruction_path))})"\n'
        )
        replay_path.chmod(0o700)
        logger.debug(
            "Pi debug launch session=%s cwd=%s replay=%s command=%s",
            session_id,
            cwd,
            replay_path,
            shlex.join([*command[:-1], "<instruction.md>"]),
        )

    def _profile_arguments(
        self,
        profile: AgentProfile,
        model: str | None = None,
        external_skills: dict[str, Path] | None = None,
    ) -> list[str]:
        arguments: list[str] = []
        selected_model = model if model is not None else profile.model
        if selected_model:
            arguments.extend(("--model", selected_model))
        if profile.effort:
            arguments.extend(("--thinking", profile.effort))
        tools = tuple(tool for tool in profile.tools if tool not in {"grep", "find", "ls"})
        if tools:
            arguments.extend(("--tools", ",".join(tools)))
        for skill in profile.skills:
            path = Path(skill)
            bundled = self.skill_root / skill
            resolved = (external_skills or {}).get(skill)
            if skill in self.managed_skills and resolved is None:
                raise ProviderError(f"managed Pi skill is unavailable: {skill}")
            if resolved is None:
                resolved = bundled if not path.is_absolute() and bundled.exists() else path
            arguments.extend(("--skill", str(resolved)))
        return arguments

    def _package_arguments(
        self, packages: tuple[ResolvedPiPackage | str, ...], paths: dict[str, Path]
    ) -> list[str]:
        legacy = tuple(
            package for package in packages if isinstance(package, str)
        )
        missing = sorted(set(legacy) - paths.keys())
        if missing:
            raise ProviderError(
                f"managed Pi package is unavailable: {', '.join(missing)}"
            )
        arguments: list[str] = []
        for package in packages:
            path = paths[package] if isinstance(package, str) else Path(package.artifact_path)
            if path.is_symlink() or not path.is_absolute() or not path.is_dir():
                raise ProviderError(f"managed Pi package is unavailable: {package}")
            if (
                isinstance(package, ResolvedPiPackage)
                and path.name in package.resources.get("skills", [])
                and not any(package.resources.get(kind) for kind in ("extensions", "prompts", "themes"))
                and (path / "SKILL.md").is_file()
            ):
                arguments.extend(("--skill", str(path / "SKILL.md")))
            else:
                arguments.extend(("-e", str(path)))
        return arguments

    def _resource_snapshot(
        self,
    ) -> tuple[dict[str, Path], dict[str, Path], dict[str, str]]:
        if self.resource_manifest is None or self.resource_root is None:
            return {}, {}, {}
        try:
            value = json.loads(self.resource_manifest.read_text())
        except (OSError, json.JSONDecodeError) as error:
            if self.managed_packages or self.managed_skills:
                raise ProviderError("managed Pi resource manifest is unavailable") from error
            return {}, {}, {}
        revisions = {
            name: revision
            for name, revision in value.items()
            if isinstance(name, str)
            and isinstance(revision, str)
            and GIT_REVISION.fullmatch(revision)
        } if isinstance(value, dict) else {}
        checkouts = {
            name: self.resource_root / "checkouts" / name / revision
            for name, revision in revisions.items()
        }
        missing = [name for name, path in checkouts.items() if not path.is_dir()]
        if missing:
            raise ProviderError(f"managed Pi resource checkout is missing: {', '.join(missing)}")
        packages = {
            name: checkouts[name] for name in self.managed_packages if name in checkouts
        }
        skills = {
            name: checkouts[name] / relative_path
            for name, relative_path in self.managed_skills.items()
            if name in checkouts
        }
        return packages, skills, revisions


def _used_skills(
    instruction: str, events: tuple[dict[str, Any], ...]
) -> tuple[str, ...]:
    skills: list[str] = []
    skill_command = instruction[7:] if instruction.startswith("/skill:") else ""
    if skill_command and not skill_command[0].isspace():
        skills.append(skill_command.split(maxsplit=1)[0])
    pending_reads: dict[str, str] = {}
    for event in events:
        event_type = event.get("type")
        tool_call_id = event.get("toolCallId")
        if event_type == "tool_execution_end" and isinstance(tool_call_id, str):
            skill = pending_reads.pop(tool_call_id, None)
            if skill and not event.get("isError"):
                skills.append(skill)
            continue
        if event_type != "tool_execution_start" or event.get("toolName") != "read":
            continue
        arguments = event.get("args")
        if not isinstance(arguments, dict) or not isinstance(tool_call_id, str):
            continue
        path = arguments.get("path") or arguments.get("file_path")
        if isinstance(path, str) and Path(path).name == "SKILL.md":
            pending_reads[tool_call_id] = Path(path).parent.name
    return tuple(dict.fromkeys(skills))


class PiRpcSession:
    def __init__(
        self,
        session_id: str,
        process: asyncio.subprocess.Process,
        on_close: Callable[[], None],
        profile: AgentProfile | None = None,
    ) -> None:
        if process.stdin is None or process.stdout is None or process.stderr is None:
            raise ProviderError("Pi RPC pipes are unavailable")
        self.session_id = session_id
        self.process = process
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.stderr = process.stderr
        self.on_close = on_close
        self.profile = profile
        self._request = 0
        self._responses: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._events: asyncio.Queue[ConversationEvent | Exception] = asyncio.Queue()
        self._command_lock = asyncio.Lock()
        self._closed = False
        self._stderr = b""
        self._reader_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())

    async def prompt(
        self, message: str, *, images: tuple[dict[str, str], ...] = ()
    ) -> AsyncIterator[ConversationEvent]:
        await self._command("prompt", message=message, images=images or None)
        if self.profile is not None:
            yield ConversationEvent("agent.selected", agent_selection(self.profile, self.session_id))
        while True:
            event = await self._events.get()
            if isinstance(event, Exception):
                raise event
            if self.profile is not None:
                usage = model_usage_event(self.profile, self.session_id, event.payload)
                if usage is not None:
                    yield ConversationEvent("model.usage", usage["payload"])
            yield event
            if event.type == "agent_end":
                return

    async def abort(self) -> None:
        await self._command("abort")

    async def get_state(self) -> ConversationState:
        data = await self._command("get_state")
        context = data.get("contextUsage")
        percent = context.get("percent") if isinstance(context, dict) else None
        return ConversationState(
            session_id=str(data.get("sessionId") or self.session_id),
            session_file=data.get("sessionFile") if isinstance(data.get("sessionFile"), str) else None,
            is_streaming=bool(data.get("isStreaming")),
            context_percent=float(percent) if isinstance(percent, int | float) else None,
            raw=data,
        )

    async def get_entries(
        self, since: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        arguments = {"since": since} if since else {}
        data = await self._command("get_entries", **arguments)
        entries = data.get("entries")
        cursor = data.get("leafId")
        return (
            [entry for entry in entries if isinstance(entry, dict)]
            if isinstance(entries, list)
            else [],
            cursor if isinstance(cursor, str) else None,
        )

    async def compact(self, instructions: str) -> str:
        data = await self._command("compact", customInstructions=instructions)
        return str(data.get("summary") or "")

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), 5)
        except TimeoutError:
            self.process.terminate()
            await self.process.wait()
        await asyncio.gather(self._reader_task, self._stderr_task, return_exceptions=True)
        self.on_close()

    async def _command(self, kind: str, **arguments: Any) -> dict[str, Any]:
        if self._closed or self.process.returncode is not None:
            raise ProviderError("Pi RPC session is closed")
        async with self._command_lock:
            self._request += 1
            request_id = f"carlo-{self._request}"
            future = asyncio.get_running_loop().create_future()
            self._responses[request_id] = future
            value = {"id": request_id, "type": kind, **arguments}
            self.stdin.write(json.dumps(value).encode() + b"\n")
            try:
                await self.stdin.drain()
                response = await future
            finally:
                self._responses.pop(request_id, None)
            if not response.get("success"):
                raise ProviderError(str(response.get("error") or f"Pi rejected {kind}"))
            data = response.get("data")
            return data if isinstance(data, dict) else {}

    async def _read_stdout(self) -> None:
        try:
            while line := await self.stdout.readline():
                try:
                    value = json.loads(line.removesuffix(b"\r\n").removesuffix(b"\n"))
                except (json.JSONDecodeError, UnicodeDecodeError) as error:
                    raise ProviderError("Pi returned malformed RPC JSON") from error
                if not isinstance(value, dict):
                    raise ProviderError("Pi returned a non-object RPC record")
                if value.get("type") == "response" and isinstance(value.get("id"), str):
                    future = self._responses.get(value["id"])
                    if future is not None and not future.done():
                        future.set_result(value)
                    continue
                event_type = value.get("type")
                if isinstance(event_type, str):
                    if event_type == "extension_error":
                        logger.warning(
                            "Pi RPC extension session=%s: %s",
                            self.session_id,
                            value.get("error") or "unknown extension error",
                        )
                    elif (
                        event_type == "extension_ui_request"
                        and value.get("method") == "notify"
                        and value.get("notifyType") in {"warning", "error"}
                    ):
                        logger.warning(
                            "Pi RPC extension session=%s: %s",
                            self.session_id,
                            value.get("message") or "unknown extension warning",
                        )
                    await self._events.put(ConversationEvent(event_type, value))
        except Exception as error:
            failure = error if isinstance(error, ProviderError) else ProviderError(str(error))
            for future in self._responses.values():
                if not future.done():
                    future.set_exception(failure)
            await self._events.put(failure)
        finally:
            if not self._closed and self.process.returncode is not None:
                detail = self._stderr.decode(errors="replace").strip()
                failure = ProviderError(detail or "Pi RPC process exited")
                for future in self._responses.values():
                    if not future.done():
                        future.set_exception(failure)
                await self._events.put(failure)

    async def _read_stderr(self) -> None:
        async for line in self.stderr:
            self._stderr = (self._stderr + line)[-PI_RPC_STDERR_LIMIT:]
            detail = line.decode(errors="replace").rstrip()
            if detail:
                logger.warning("Pi RPC stderr session=%s: %s", self.session_id, detail)


def _final_output(events: tuple[dict[str, Any], ...]) -> str:
    for event in reversed(events):
        if isinstance(event.get("output"), str):
            return event["output"]
        message = event.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        if message.get("stopReason") == "length":
            raise OutputLimitError(
                "Pi response was truncated at the model output token limit; task completion is unconfirmed"
            )
        if message.get("stopReason") == "error" and isinstance(
            message.get("errorMessage"), str
        ):
            error_message = message["errorMessage"]
            if "prompt too long" in error_message.lower() and "context window" in error_message.lower():
                raise ContextLimitError(error_message)
            raise ProviderError(error_message)
        content = message.get("content", [])
        text = "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
        if text:
            return text
    raise ProviderError("Pi returned no final output")
