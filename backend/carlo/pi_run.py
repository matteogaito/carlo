"""Open a manual Pi terminal with a managed CARLO profile."""

import argparse
import asyncio
import os
import sys
from dataclasses import replace
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from .config import Settings
from .db import make_engine, make_session_factory
from .model_providers import (
    CredentialCipher, IMPLEMENTATION_TOOLS, READ_ONLY_TOOLS, ModelProviderError, resolve_agent_profile,
)
from .models import AgentProfile, Project
from .orchestrator import IMPLEMENTATION_LOCK
from .pi_runtime import managed_pi_provider
from .provider import ProviderError


async def run(profile_name: str, project: str) -> int:
    settings = Settings.from_env()
    engine = make_engine(settings)
    try:
        async with make_session_factory(engine)() as session:
            record = await session.scalar(select(AgentProfile).where(AgentProfile.name == profile_name))
            if record is None or not record.active or record.provider != "pi":
                raise ProviderError(f"no active Pi profile named {profile_name!r}")
            projects = (await session.scalars(select(Project))).all()
            path = next((item.repository_path for item in projects if item.key == project.upper()), project)
            checkout = Path(path).expanduser().resolve()
            if not (checkout / ".git").exists():
                raise ProviderError(f"project must be a Git checkout root or registered key: {project}")
            registered = next((item for item in projects if Path(item.repository_path).resolve() == checkout), None)
            key = settings.credential_encryption_key
            cipher = CredentialCipher.from_base64(key) if key and "CHANGE_ME" not in key else None
            default_tools = READ_ONLY_TOOLS if profile_name in {"plan", "technical-plan"} else IMPLEMENTATION_TOOLS
            profile = await resolve_agent_profile(session, record, cipher, default_tools=default_tools, project=registered)
            if profile_name == "technical-plan":
                tools = tuple(tool for tool in profile.tools if tool in READ_ONLY_TOOLS)
                profile = replace(profile, tools=tools, permissions={**profile.permissions, "tools": list(tools)})

        provider = managed_pi_provider(settings, session_directory="pi-manual-sessions")
        if not registered:
            return await provider.run_interactive(profile, str(checkout))

        # The worker may switch branches and checkpoint changes in the registered checkout.
        async with engine.connect() as connection:
            lock = {"key": IMPLEMENTATION_LOCK}
            acquired = await connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), lock)
            await connection.commit()
            if not acquired:
                raise ProviderError("CARLO is executing a task. Use a separate Git worktree or retry when the worker is idle.")
            try:
                return await provider.run_interactive(profile, str(checkout))
            finally:
                await connection.execute(text("SELECT pg_advisory_unlock(:key)"), lock)
                await connection.commit()
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(prog="carlo-pi-run", description=__doc__)
    parser.add_argument("--as", dest="profile", default="implementation", metavar="PROFILE")
    parser.add_argument("--project", required=True, help="registered project key or Git checkout path")
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("Pi needs a terminal. When invoking over SSH, use ssh -t.")
    os.umask(0o077)
    try:
        exit_code = asyncio.run(run(args.profile, args.project))
        return 128 - exit_code if exit_code < 0 else exit_code
    except KeyboardInterrupt:
        return 130
    except SQLAlchemyError:
        print("carlo-pi-run: cannot read the local CARLO database", file=sys.stderr)
    except (OSError, ProviderError, ModelProviderError, ValueError) as error:
        print(f"carlo-pi-run: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
