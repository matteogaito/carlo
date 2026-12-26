import asyncio
import base64
import http.client
import json
import re
import tempfile
from pathlib import Path
from typing import Literal

import yaml
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .actions import minimal_environment
from .model_providers import CredentialCipher
from .models import PipelineResource, Project
from .standards import Standards

Resource = PipelineResource
DEFAULT_KINDS = ("kubernetes", "registry")
DNS = r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$"


class ResourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_.-]{0,99}$")
    kind: Literal["kubernetes", "registry", "variable", "secret", "file"]
    value: str = Field(default="", max_length=1048576, repr=False)
    encoded: bool = False
    endpoint: str = Field(default="", max_length=260)
    username: str = Field(default="", max_length=255)
    tags: list[str] = Field(default_factory=list, max_length=50)
    is_default: bool = False


class Bindings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    standards: Standards = Field(default_factory=Standards)
    build: int | None = None
    test: int | None = None
    prod: int | None = None
    registry: int | None = None
    build_namespace: str = Field(default="carlo-build", pattern=DNS, max_length=63)
    test_namespace: str | None = Field(default=None, pattern=DNS, max_length=63)
    prod_namespace: str | None = Field(default=None, pattern=DNS, max_length=63)
    inputs: list[int] = Field(default_factory=list, max_length=100)


def bindings(project: Project) -> Bindings:
    return Bindings.model_validate(project.policies.get("cicd", {}))


def release_name(project: Project) -> str:
    return re.sub("[^a-z0-9]+", "-", project.name.lower())[:53].strip("-") or project.key.lower()


def validate_config(value: str) -> str:
    # kubectl must never execute a credential plugin or read local files from user input.
    try:
        if any(isinstance(token, yaml.tokens.AliasToken) for token in yaml.scan(value)):
            raise ValueError
        config = yaml.safe_load(value)
        if not isinstance(config, dict) or config["kind"] != "Config" or not config["current-context"]:
            raise ValueError
        if set(config) - {"apiVersion", "kind", "current-context", "contexts", "clusters", "users", "preferences"}:
            raise ValueError
        for item in config["clusters"]:
            if set(item) != {"name", "cluster"}:
                raise ValueError
            cluster = item["cluster"]
            if not cluster["server"].startswith("https://") or set(cluster) - {
                "server", "certificate-authority-data", "tls-server-name", "disable-compression"
            }:
                raise ValueError
        for item in config["users"]:
            if set(item) != {"name", "user"}:
                raise ValueError
            user = item["user"]
            if not user or not all(isinstance(v, str) for v in user.values()) or set(user) - {"token", "client-certificate-data", "client-key-data"}:
                raise ValueError
        if not config["clusters"] or not config["users"] or not config["contexts"]:
            raise ValueError
        return json.dumps(config, allow_nan=False)
    except (AttributeError, TypeError, KeyError, ValueError, RecursionError, yaml.YAMLError):
        raise HTTPException(422, "Use a self-contained HTTPS kubeconfig with embedded credentials") from None


def view(item: Resource) -> dict:
    return dict(id=item.id, name=item.name, kind=item.kind, is_default=item.is_default,
                **item.properties)


def reveal(item: Resource, cipher: CredentialCipher | None) -> str:
    if item.kind == "variable":
        return item.properties["value"]
    if cipher is None or not item.ciphertext or not item.nonce:
        raise HTTPException(409, "Credential encryption unavailable")
    return cipher.decrypt(item.ciphertext, item.nonce)


async def inventory(session: AsyncSession) -> list[Resource]:
    return list(await session.scalars(select(Resource).order_by(Resource.name)))


async def resource(session: AsyncSession, resource_id: int) -> Resource:
    item = await session.get(Resource, resource_id)
    if item is None:
        raise HTTPException(404, "Resource not found")
    return item


async def save_resource(session, payload: ResourceInput, cipher, resource_id=None):
    item = await resource(session, resource_id) if resource_id is not None else Resource(kind=payload.kind)
    if item.kind != payload.kind or (payload.is_default and item.kind not in DEFAULT_KINDS):
        raise HTTPException(422, "Invalid resource type or default")
    props = {}
    value = payload.value
    if "\x00" in value or any("\x00" in tag for tag in payload.tags):
        raise HTTPException(422, "Resource values must be text without NUL bytes")
    if item.kind not in DEFAULT_KINDS and not re.fullmatch("[A-Z_][A-Z0-9_]*", payload.name):
        raise HTTPException(422, "Use an uppercase environment variable name")
    if item.kind == "registry":
        endpoint = payload.endpoint.removeprefix("https://").rstrip("/")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]{1,5})?", endpoint) or not payload.username or any(c in payload.username for c in ":\x00\n\r"):
            raise HTTPException(422, "Provide a registry host and username")
        props = {"endpoint": endpoint, "username": payload.username}
        if not value and item.properties != props:
            raise HTTPException(422, "Re-enter credentials for a changed registry")
    if item.kind == "kubernetes":
        props["tags"] = payload.tags
        if value:
            value = validate_config(value)
    if item.kind == "file" and value:
        if payload.encoded:
            try:
                base64.b64decode(value, validate=True)
            except ValueError:
                raise HTTPException(422, "Invalid file encoding") from None
        else:
            value = base64.b64encode(value.encode()).decode()
    if item.kind == "variable":
        props["value"] = value
    elif value:
        if not cipher:
            raise HTTPException(409, "Configure credential encryption first")
        encrypted = cipher.encrypt(value)
        item.ciphertext, item.nonce = encrypted.ciphertext, encrypted.nonce
    elif not item.ciphertext:
        raise HTTPException(422, "A protected value is required")
    if payload.is_default:
        await session.execute(update(Resource).where(
            Resource.kind == item.kind, Resource.is_default.is_(True)
        ).values(is_default=False))
    item.properties, item.name, item.is_default = props, payload.name, payload.is_default
    session.add(item)
    try:
        await session.commit()
        await session.refresh(item)
    except IntegrityError:
        raise HTTPException(409, "Duplicate resource name or default") from None
    return view(item)


def selected(items, config: Bindings, slot: str) -> Resource:
    kind = "registry" if slot == "registry" else "kubernetes"
    key = getattr(config, slot)
    for item in items:
        if item.kind == kind and (item.is_default if key is None else item.id == key):
            return item
    raise HTTPException(409, f"Configure {slot} ({kind}) first")


def inputs(items, config):
    result = [r for r in items if r.id in config.inputs and r.kind not in DEFAULT_KINDS]
    if len(result) != len(config.inputs):
        raise HTTPException(409, "Unknown or duplicate workflow input")
    return result


def registry_auth(item: Resource, value: str) -> str:
    return base64.b64encode(f"{item.properties['username']}:{value}".encode()).decode()


def check_registry(item: Resource, value: str) -> bool:
    connection = http.client.HTTPSConnection(item.properties["endpoint"], timeout=8)
    try:
        connection.request("GET", "/v2/", headers={"Authorization": "Basic " + registry_auth(item, value)})
        return connection.getresponse().status == 200
    finally:
        connection.close()


async def probe(item, cipher, namespace):
    value = reveal(item, cipher)
    try:
        if item.kind == "registry":
            return {"ok": await asyncio.to_thread(check_registry, item, value)}
        if item.kind != "kubernetes":
            return {"ok": True}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config"
            path.write_text(value)
            async def allowed(verb, obj):
                process = await asyncio.create_subprocess_exec(
                    "kubectl", "--kubeconfig", str(path), "--request-timeout=8s",
                    "-n", namespace, "auth", "can-i", verb, obj,
                    env=minimal_environment({"HOME": folder}),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                )
                stdout, _ = await process.communicate()
                if stdout.strip() not in (b"yes", b"no"):
                    raise OSError
                return stdout.strip() == b"yes"
            return {"ok": True, "build": await allowed("create", "jobs.batch"),
                    "deploy": await allowed("patch", "deployments.apps")}
    except (OSError, http.client.HTTPException):
        return {"ok": False}
