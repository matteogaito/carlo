import asyncio
import base64
import json
import os
import re
import sys
import tarfile
import tempfile
from pathlib import Path
from uuid import uuid4

import yaml
from fastapi import HTTPException

from . import pipelines, resources
from .actions import minimal_environment, redact
from .models import ActionRun, Project, User


class PipelineError(Exception):
    pass


def build_job(name):
    container = {
        "name": "buildkit", "image": "moby/buildkit:rootless",
        "command": ["sh", "-ec", "mkdir -p /tmp/src /tmp/auth; while ! test -f /tmp/done; do sleep 1; done"],
        "env": [{"name": "DOCKER_CONFIG", "value": "/tmp/auth"},
                {"name": "BUILDKITD_FLAGS", "value": "--oci-worker-no-process-sandbox"}],
        "securityContext": {
            "runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000,
            "seccompProfile": {"type": "Unconfined"}, "appArmorProfile": {"type": "Unconfined"},
        },
        "volumeMounts": [{"name": "state", "mountPath": "/home/user/.local/share/buildkit"}],
    }
    return {
        "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name},
        "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 1800, "ttlSecondsAfterFinished": 300,
                 "template": {"spec": {"restartPolicy": "Never", "automountServiceAccountToken": False,
                                       "securityContext": {"fsGroup": 1000},
                                       "containers": [container], "volumes": [{"name": "state", "emptyDir": {}}]}}},
    }


def check_manifests(rendered, spec):
    found = False
    for manifest in yaml.safe_load_all(rendered):
        if not manifest:
            continue
        meta = manifest.get("metadata", {})
        if meta.get("namespace", spec["namespace"]) != spec["namespace"]:
            raise PipelineError("Chart targets a different namespace")
        if manifest.get("kind") == "Deployment" and meta.get("name") == spec["release"]:
            containers = manifest["spec"]["template"]["spec"]["containers"]
            if not any(item.get("image") == spec["image"] for item in containers):
                raise PipelineError("Chart does not use the published digest")
            found = True
    if not found:
        raise PipelineError("Missing Deployment named after the release")


class PipelineRunner:
    def __init__(self, executor, run, project, workspace):
        self.workspace = workspace
        self.executor = executor
        self.run = run
        self.project = project
        self.spec = run.definition["pipeline"].copy()
        self.secrets = set()
        self.values = {}
        self.jobs = {}

    async def execute(self):
        if self.run.current_step is not None:
            for step in self.run.steps:
                if step.status == "running":
                    await self.executor._finish_step(step.id, "failed", None)
                elif step.status == "pending":
                    await self.executor._skip(step.id)
            await self.log("[CARLO] Interrupted. Check the target before starting another run.\n")
            await self.executor._finish(self.run.id, "interrupted", None)
            return
        with tempfile.TemporaryDirectory(prefix="carlo-ci-") as folder:
            self.folder = Path(folder)
            self.env = minimal_environment({"HOME": folder})
            self.repository = Path(self.project.repository_path).resolve()
            self.artifacts = Path(self.run.artifact_path).parent / "artifacts"
            self.archive = self.folder / "source.tar"
            environment = self.spec["environment"]
            operations = {
                "test": [self.test, self.build, self.deploy, self.verify],
                "prod": [self.deploy, self.verify],
                "workflow": [self.workflow],
            }[environment]
            status = "succeeded"
            for step, operation in zip(self.run.steps, operations, strict=True):
                if status != "succeeded":
                    await self.executor._skip(step.id)
                    continue
                await self.executor._start_step(self.run.id, step.id)
                try:
                    if await self.executor._cancel_requested(self.run.id):
                        raise InterruptedError
                    await self.resolve()
                    await self.log(f"$ {step.command}\n")
                    async with asyncio.timeout(2100):
                        await self.monitor(operation)
                except HTTPException as error:
                    status = "failed"
                    await self.log(f"[CARLO] {error.detail}\n")
                except InterruptedError:
                    status = "cancelled"
                except Exception as error:
                    status = "failed"
                    detail = str(error) if isinstance(error, PipelineError) else type(error).__name__
                    await self.log(f"[CARLO] {detail}\n")
                await self.persist()
                await self.executor._finish_step(step.id, status, self.exit_code(status))
            await self.executor._finish(self.run.id, status, self.exit_code(status))

    @staticmethod
    def exit_code(status):
        return {"succeeded": 0, "failed": 1, "cancelled": None}[status]

    async def monitor(self, operation):
        task = asyncio.create_task(operation())
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=0.5)
                if await self.executor._cancel_requested(self.run.id):
                    raise InterruptedError
            await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def persist(self):
        async with self.executor.session_factory() as session:
            current = await session.get(ActionRun, self.run.id)
            current.definition = {**current.definition, "pipeline": self.spec}
            await session.commit()

    async def resolve(self):
        async with self.executor.session_factory() as session:
            user = await session.get(User, self.run.requested_by_id)
            project = await session.get(Project, self.project.id)
            if not user or not user.active or user.role != "admin":
                raise PipelineError("Authorization revoked")
            items = await resources.inventory(session)
            if self.spec["environment"] == "workflow":
                inputs = resources.inputs(items, resources.bindings(project))
                actual = {"resources": {item.name: pipelines.reference(item) for item in inputs}}
            else:
                actual = await pipelines.release(session, project, items, environment=self.spec["environment"])
                if self.spec.get("standard") != actual.get("standard"):
                    raise PipelineError("Deployment standard changed. Review the destination again.")
            if any(self.spec.get(k) != v for k, v in actual.items()):
                raise PipelineError("Pipeline settings changed. Review the destination again.")
            for slot, ref in actual["resources"].items():
                item = next(i for i in items if i.id == ref["id"])
                value = resources.reveal(item, self.executor.cipher)
                self.values[slot] = (item, value)
                if item.kind != "variable":
                    self.secrets.update([value, *value.splitlines()])
                if item.kind == "registry":
                    self.secrets.add(resources.registry_auth(item, value))
                if item.kind == "kubernetes":
                    for entry in json.loads(value)["users"]:
                        self.secrets.update(entry["user"].values())

    async def log(self, output):
        await self.executor._append(self.run, output, tuple(self.secrets))

    async def command(self, *args, cwd=None, stdin=None, show=False, env=None):
        streaming = show or args[0] == "act"
        data = isinstance(stdin, bytes)
        try:
            process = await asyncio.create_subprocess_exec(
                *args, cwd=cwd or self.folder, env=env or self.env, start_new_session=True,
                stdin=asyncio.subprocess.PIPE if data else stdin or asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, limit=1024 * 1024,
                stderr=asyncio.subprocess.STDOUT if streaming else asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            raise PipelineError(f"{args[0]} not installed") from None
        try:
            if streaming:
                while block := await process.stdout.read(65536):
                    if not block.endswith(b"\n"):
                        block += await process.stdout.readline()
                    output = block.decode(errors="replace")
                    if args[0] == "act":
                        await self.act_output(output)
                    else:
                        await self.log(output)
                await process.wait()
                out, err = b"", b""
            else:
                out, err = await process.communicate(stdin if data else None)
        finally:
            if process.returncode is None:
                await self.executor._terminate_group(process.pid)
                await process.communicate()
        stdout, stderr = out.decode(errors="replace"), err.decode(errors="replace")
        if process.returncode:
            if stderr:
                await self.log(stderr)
            raise PipelineError(f"{args[0]} exited {process.returncode}")
        return stdout.strip()

    async def test(self):
        with tempfile.TemporaryDirectory(prefix="carlo-test-") as home:
            await self.command("make", "test", cwd=self.workspace, show=True,
                               env=minimal_environment({"HOME": home}))

    def kube(self, slot):
        path = self.folder / f"{slot}.json"
        path.write_text(self.values[slot][1])
        path.chmod(0o600)
        namespace = self.spec["build_namespace" if slot == "build" else "namespace"]
        return ["--kubeconfig", str(path), "--namespace", namespace]

    async def build(self):
        registry, password = self.values["registry"]
        host = registry.properties["endpoint"]
        repo = f"{host}/{self.spec['release']}"
        tag = f"{repo}:{self.run.commit_sha}-{self.run.id}"
        config = {"auths": {host: {"auth": resources.registry_auth(registry, password)}}}
        name = f"carlo-{self.run.id}-{uuid4().hex[:10]}"
        kube = ["kubectl", *self.kube("build")]
        job = "job/" + name
        execute = [*kube, "exec", job, "--"]
        await self.command(*kube, "create", "-f", "-", stdin=json.dumps(build_job(name)).encode())
        try:
            await self.command(*kube, "wait", "--for=jsonpath={.status.active}=1", job, "--timeout=120s")
            await self.command(*kube, "wait", "--for=condition=Ready", "pod", "-l", f"job-name={name}", "--timeout=180s")
            await self.command(*kube, "exec", "-i", job, "--", "sh", "-ec",
                               "umask 077; cat > /tmp/auth/config.json", stdin=json.dumps(config).encode())
            await self.command("git", "-C", str(self.repository), "archive",
                               "--output=" + str(self.archive), self.run.commit_sha)
            with self.archive.open("rb") as source:
                await self.command(*kube, "exec", "-i", job, "--", "tar", "-xf", "-", "-C", "/tmp/src",
                                   stdin=source)
            await self.command(*execute, "buildctl-daemonless.sh", "build", "--frontend", "dockerfile.v0",
                               "--local", "context=/tmp/src", "--local", "dockerfile=/tmp/src",
                               "--output", f"type=image,name={tag},push=true", "--metadata-file", "/tmp/result.json",
                               show=True)
            result = await self.command(*execute, "cat", "/tmp/result.json")
            digest = json.loads(result).get("containerimage.digest", "")
            if not re.fullmatch("sha256:[a-f0-9]{64}", digest):
                raise PipelineError("Missing or invalid BuildKit image digest")
            self.spec["image"] = repo + "@" + digest
            await self.log(self.spec["image"] + "\n")
            await self.command(*execute, "touch", "/tmp/done")
        finally:
            await self.command(*kube, "delete", job, "--wait=false", "--ignore-not-found", "--request-timeout=20s")

    async def deploy(self):
        env = self.spec["environment"]
        await self.command("git", "-C", str(self.repository), "archive",
                           "--output=" + str(self.archive), self.run.commit_sha, "deploy/helm")
        with tarfile.open(self.archive) as source:
            if any(entry.issym() or entry.islnk() for entry in source):
                raise PipelineError("Chart must be self-contained")
            source.extractall(self.folder, filter="data")
        chart = self.folder / "deploy/helm"
        args = [self.spec["release"], str(chart), "-f", str(chart / f"values-{env}.yaml"),
                "--set-string", "image=" + self.spec["image"], "--no-hooks"]
        namespace = self.spec["namespace"]
        rendered = await self.command("helm", "template", *args, "--namespace", namespace)
        check_manifests(rendered, self.spec)
        await self.command("helm", "upgrade", "--install", *args, *self.kube(env),
                           "--reset-values", "--wait", "--timeout", "5m")

    async def verify(self):
        kube = ["kubectl", *self.kube(self.spec["environment"])]
        target = "deployment/" + self.spec["release"]
        await self.command(*kube, "rollout", "status", target, "--timeout=5m", show=True)
        result = await self.command(*kube, "get", target, "-o", "json")
        containers = json.loads(result)["spec"]["template"]["spec"]["containers"]
        if not any(item["image"] == self.spec["image"] for item in containers):
            raise PipelineError("Deployment image does not match the published digest")
        self.spec["verified"] = True
        await self.log("Verified " + self.spec["image"] + "\n")

    async def workflow(self):
        path = self.workspace / self.spec["workflow"]
        if not path.resolve().is_relative_to(self.workspace) or not path.is_file():
            raise PipelineError("Invalid workflow path")
        args = ["act", "--detect-event", "--json", "--rm", "-W", str(path), "--no-cache-server",
                "--container-daemon-socket", "-", "--artifact-server-path", str(self.artifacts),
                "--artifact-server-addr", "127.0.0.1", "--env-file", os.devnull, "--input-file", os.devnull,
                "-P", "self-hosted=-self-hosted"]
        if sys.platform == "darwin":
            args += ["-P", "macos-latest=-self-hosted"]
        files = self.folder / "files"
        for name, (item, value) in self.values.items():
            if item.kind == "file":
                files.mkdir(mode=0o700, exist_ok=True)
                path = files / name
                content = base64.b64decode(value, validate=True)
                path.write_bytes(content)
                self.secrets.update(content.decode(errors="replace").splitlines())
                self.secrets.add(str(path))
                self.values[name] = (item, str(path))
        if files.exists():
            args += ["--container-options", f"--volume={files}:{files}:ro"]
        for flag, variable in [("--var-file", True), ("--secret-file", False)]:
            file = self.folder / flag
            file.write_text("".join(
                f"{name}=" + json.dumps(value, ensure_ascii=False).replace("$", r"\$") + "\n"
                for name, (item, value) in self.values.items() if (item.kind == "variable") == variable
            ))
            args += [flag, str(file)]
        await self.command(*args, cwd=self.workspace)
        if self.artifacts.exists():
            self.spec["artifacts"] = [
                redact(str(path.relative_to(self.artifacts)), self.secrets)
                for path in self.artifacts.rglob("*") if path.is_file() and not path.is_symlink()
            ]
        if not self.jobs or any(job.get("result") not in {"success", "skipped"} for job in self.jobs.values()):
            raise PipelineError("act did not complete all jobs")

    async def act_output(self, data):
        messages = []
        for line in data.splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                messages.append(line)
                continue
            if not isinstance(entry, dict):
                continue
            messages.append(str(entry.get("msg", "")))
            if name := redact(str(entry.get("job", "")), self.secrets):
                job = self.jobs.setdefault(name, {"name": name, "steps": [], "result": "interrupted"})
                if "jobResult" in entry:
                    job["result"] = redact(str(entry["jobResult"]), self.secrets)
                if "stepResult" in entry:
                    job["steps"].append({"name": redact(str(entry.get("step", "")), self.secrets),
                                         "result": redact(str(entry["stepResult"]), self.secrets),
                                         "ms": (entry.get("executionTime") or 0) // 1000000})
        self.spec["jobs"] = list(self.jobs.values())
        await self.log("\n".join(messages) + "\n")
