import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

RUNNER = Path(__file__).resolve().parents[2] / "scripts/carlo-command-runner.py"


def alive(pid):
    state = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True).stdout.strip()
    return bool(state and not state.startswith("Z"))


@pytest.mark.parametrize("mode", ["timeout", "wrapper_killed", "background", "owner_exit"])
def test_pi_command_guardian_cleans_foreground_and_orphan_groups(tmp_path, mode):
    script = tmp_path / "hang.py"
    script.write_text(
        "import os, signal, time\nfrom pathlib import Path\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "Path('pid').write_text(str(os.getpid()))\nprint('ready', flush=True)\ntime.sleep(60)\n"
    )
    events = tmp_path / "events.jsonl"
    owner = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"]) if mode == "owner_exit" else None
    timeout = 0.4 if mode in {"timeout", "background"} else 30
    command = f"{sys.executable} {script}"
    if mode in {"background", "owner_exit"}:
        command += " > command.log 2>&1 &"
    process = subprocess.Popen(
        [sys.executable, str(RUNNER), "--timeout", str(timeout), "--owner", str(owner.pid if owner else os.getpid()), "--", "/bin/bash", "-c", command],
        cwd=tmp_path, env={**os.environ, "CARLO_COMMAND_WATCHDOG_EVENTS": str(events)},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    pid = None
    try:
        for _ in range(200):
            if (tmp_path / "pid").exists():
                break
            if process.poll() is not None and mode not in {"background", "owner_exit"}:
                break
            time.sleep(0.01)
        assert (tmp_path / "pid").exists(), process.communicate(timeout=1)
        pid = int((tmp_path / "pid").read_text())
        if mode == "wrapper_killed":
            process.kill()
        elif mode == "owner_exit":
            assert process.wait(timeout=2) == 0
            owner.terminate()
            owner.wait(timeout=2)
        stdout, stderr = process.communicate(timeout=9)
        assert process.returncode == (124 if mode == "timeout" else -9 if mode == "wrapper_killed" else 0)
        if mode == "timeout":
            assert b"timed out" in stderr
        for _ in range(90):
            if not alive(pid):
                break
            time.sleep(0.1)
        assert not alive(pid)
        rows = [json.loads(line) for line in events.read_text().splitlines()]
        assert rows[0]["kind"] == "started"
        assert any(row["kind"] == ("timed_out" if mode in {"timeout", "background"} else "interrupted") for row in rows)
    finally:
        process.kill() if process.poll() is None else None
        process.communicate()
        if owner and owner.poll() is None:
            owner.kill()
            owner.wait()
        if pid and alive(pid):
            os.kill(pid, signal.SIGKILL)
