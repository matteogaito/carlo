#!/usr/bin/env python3
"""Bound one Pi shell command and its background process group."""

import argparse
import json
import os
from pathlib import Path
import select
import shlex
import signal
import subprocess
import sys
import time


def group_alive(pid):
    try:
        os.killpg(pid, 0)
        return True
    except ProcessLookupError:
        return False


def owner_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except ProcessLookupError:
        return False


def terminate_group(pid):
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    until = time.monotonic() + 5
    while group_alive(pid) and time.monotonic() < until:
        time.sleep(0.05)
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def emit(path, metadata, kind):
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        os.write(descriptor, (json.dumps({**metadata, "kind": kind}) + "\n").encode())
    finally:
        os.close(descriptor)


def watch(parent, pid, owner, deadline, pipe, events, metadata):
    os.setsid()
    null = os.open(os.devnull, os.O_RDWR)
    for descriptor in (0, 1, 2):
        os.dup2(null, descriptor)
    os.close(null)
    completed = False
    while group_alive(pid):
        ready, _, _ = select.select([pipe], [], [], min(1, max(0, deadline - time.monotonic())))
        if ready:
            data = os.read(pipe, 1)
            if data == b"D":
                completed = True
            elif data == b"F" or not data and not completed:
                terminate_group(pid)
                emit(events, metadata, "interrupted")
                return
        if time.monotonic() >= deadline:
            terminate_group(pid)
            emit(events, {**metadata, "background": completed}, "timed_out")
            return
        if not owner_alive(owner) or not completed and os.getppid() != parent:
            terminate_group(pid)
            emit(events, metadata, "interrupted")
            return
        if completed:
            # EOF is always readable; avoid spinning while background work remains.
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
    emit(events, metadata, "finished")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, required=True)
    parser.add_argument("--owner", type=int, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or not 0 < args.timeout <= 1800 or args.owner <= 0:
        parser.error("a command, positive owner and timeout up to 1800 seconds are required")
    deadline = time.monotonic() + args.timeout
    child = subprocess.Popen(command, start_new_session=True)
    parent = os.getpid()
    pipe, writer = os.pipe()
    events = os.environ.get("CARLO_COMMAND_WATCHDOG_EVENTS")
    metadata = {"pid": child.pid, "owner_pid": args.owner, "timeout_seconds": args.timeout, "command": shlex.join(command)[:500]}
    try:
        emit(events, metadata, "started")
        guardian = os.fork()
    except BaseException:
        os.close(pipe)
        os.close(writer)
        terminate_group(child.pid)
        child.wait()
        raise
    if guardian == 0:
        os.close(writer)
        try:
            watch(parent, child.pid, args.owner, deadline, pipe, events, metadata)
        finally:
            os._exit(0)
    os.close(pipe)
    try:
        code = child.wait()
        try:
            os.write(writer, b"D" if code == 0 else b"F")
        except OSError:
            # Guardian may have already exited after killing the group; nothing left to notify.
            pass
    finally:
        os.close(writer)
    if code != 0 or time.monotonic() >= deadline:
        os.waitpid(guardian, 0)
    if time.monotonic() >= deadline:
        print(f"CARLO: command timed out after {args.timeout:g}s", file=sys.stderr)
        return 124
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main())
