from pathlib import Path
import base64
import json
import os
import signal
import subprocess
import sys

import pytest

from carlo.config import Settings
from carlo.production import validate_production_settings


ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("explicit", [False, True])
def test_service_uses_the_user_npm_pi_unless_an_explicit_executable_is_configured(tmp_path, explicit):
    import shutil

    install = tmp_path / "install"
    scripts = install / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/carlo-service.sh", scripts / "carlo-service.sh")
    venv = install / "backend/.venv/bin"
    venv.mkdir(parents=True)
    uvicorn = venv / "uvicorn"
    uvicorn.write_text('#!/bin/sh\nprintf "%s" "$CARLO_PI_EXECUTABLE"\n')
    uvicorn.chmod(0o755)
    prefix = tmp_path / "npm-global"
    (prefix / "bin").mkdir(parents=True)
    npm_pi = prefix / "bin/pi"
    npm_pi.write_text('#!/bin/sh\nexit 0\n')
    npm_pi.chmod(0o755)
    npm = tmp_path / "npm"
    npm.write_text(f'#!/bin/sh\nprintf "%s" "{prefix}"\n')
    npm.chmod(0o755)
    config = tmp_path / "config/carlo"
    config.mkdir(parents=True)
    selected = "/custom/pi" if explicit else "pi"
    (config / ".env.production").write_text(f'CARLO_PI_EXECUTABLE={selected}\n')
    result = subprocess.run(["/bin/bash", str(scripts / "carlo-service.sh"), "api"],
        capture_output=True, text=True, timeout=5,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
             "XDG_CONFIG_HOME": str(tmp_path / "config"), "CARLO_NPM_EXECUTABLE": str(npm)})
    assert result.returncode == 0, result.stderr
    assert result.stdout == (selected if explicit else str(npm_pi))


def test_debug_enables_verbose_timestamped_api_and_worker_logs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    assert Settings.from_env().log_level == "INFO"
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    assert Settings.from_env().log_level == "DEBUG"
    api = subprocess.run(
        [
            sys.executable,
            "-c",
            "import logging, uvicorn; from carlo.logging_config import configure_api_logging; "
            "uvicorn.Config('unused:app', log_config='logging.ini'); "
            "configure_api_logging('DEBUG'); "
            "logging.getLogger('carlo.api').debug('api probe')",
        ],
        cwd=ROOT / "backend",
        check=True,
        capture_output=True,
        text=True,
    )
    worker = subprocess.run(
        [
            sys.executable,
            "-c",
            "import logging; from carlo.logging_config import configure_logging; "
            "configure_logging('DEBUG'); logging.getLogger('carlo.worker').debug('worker probe')",
        ],
        cwd=ROOT / "backend",
        check=True,
        capture_output=True,
        text=True,
    )

    assert "T" in api.stderr.split(" api probe", 1)[0]
    assert "T" in worker.stderr.split(" worker probe", 1)[0]


def test_launchd_unload_waits_in_the_requested_domain(tmp_path: Path) -> None:
    state = tmp_path / "calls"
    state.write_text("0")
    launchctl = tmp_path / "launchctl"
    launchctl.write_text(
        "#!/bin/sh\n"
        "calls=$(cat \"$CARLO_TEST_STATE\")\n"
        "[ \"$1 $2\" = 'print gui/502/com.carlo.service' ] || exit 9\n"
        "[ \"$calls\" -ge 2 ] && exit 3\n"
        "echo $((calls + 1)) > \"$CARLO_TEST_STATE\"\n"
    )
    launchctl.chmod(0o755)

    result = subprocess.run(
        [
            "/bin/bash",
            str(ROOT / "scripts" / "wait-launchd-unloaded.sh"),
            "com.carlo.service",
            "gui/502",
        ],
        env={
            **os.environ,
            "CARLO_LAUNCHCTL_BIN": str(launchctl),
            "CARLO_SLEEP_BIN": "/usr/bin/true",
            "CARLO_TEST_STATE": str(state),
        },
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert state.read_text().strip() == "2"


def test_launchd_bootstrap_retries_transient_failure(tmp_path: Path) -> None:
    state = tmp_path / "calls"
    state.write_text("0")
    launchctl = tmp_path / "launchctl"
    launchctl.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  bootstrap) calls=$(cat \"$CARLO_TEST_STATE\"); "
        "echo $((calls + 1)) > \"$CARLO_TEST_STATE\"; [ \"$calls\" -ge 1 ];;\n"
        "  print) calls=$(cat \"$CARLO_TEST_STATE\"); "
        "if [ \"$calls\" -eq 0 ]; then exit 3; else exit 0; fi;;\n"
        "  kickstart) exit 37;;\n"
        "  *) exit 9;;\n"
        "esac\n"
    )
    launchctl.chmod(0o755)

    result = subprocess.run(
        [
            "/bin/bash",
            str(ROOT / "scripts" / "launchd-bootstrap.sh"),
            "gui/502",
            str(tmp_path / "service.plist"),
            "com.carlo.service",
        ],
        env={
            **os.environ,
            "CARLO_LAUNCHCTL_BIN": str(launchctl),
            "CARLO_SLEEP_BIN": "/usr/bin/true",
            "CARLO_TEST_STATE": str(state),
        },
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert state.read_text().strip() == "2"


def test_launchd_bootstrap_restarts_an_existing_service(tmp_path: Path) -> None:
    marker = tmp_path / "kickstarted"
    launchctl = tmp_path / "launchctl"
    launchctl.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  print) exit 0;;\n"
        "  bootstrap) exit 9;;\n"
        "  kickstart) echo restarted > \"$CARLO_TEST_MARKER\";;\n"
        "esac\n"
    )
    launchctl.chmod(0o755)

    result = subprocess.run(
        [
            "/bin/bash",
            str(ROOT / "scripts" / "launchd-bootstrap.sh"),
            "gui/502",
            str(tmp_path / "service.plist"),
            "com.carlo.service",
        ],
        env={
            **os.environ,
            "CARLO_LAUNCHCTL_BIN": str(launchctl),
            "CARLO_SLEEP_BIN": "/usr/bin/true",
            "CARLO_TEST_MARKER": str(marker),
        },
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert marker.read_text().strip() == "restarted"


@pytest.mark.parametrize("output,code,ready", [
    ("Automation Mode is disabled.\nThis device DOES NOT REQUIRE user authentication to enable Automation Mode.\n", 0, True),
    ("Automation Mode is enabled.\nThis device requires user authentication to enable Automation Mode.\n", 0, False),
    ("", 0, False),
    ("This device DOES NOT REQUIRE user authentication", 1, False),
])
def test_macos_preflight_reports_authentication_not_current_automation_mode(monkeypatch, capsys, output, code, ready):
    from carlo import production

    calls = []
    def query(command, **kwargs):
        calls.append(command)
        assert kwargs["timeout"] <= 5
        return subprocess.CompletedProcess(command, code, stdout=output, stderr="")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", query)
    assert production.report_macos_ui_automation() is ready
    text = capsys.readouterr().out
    assert calls == [["/usr/bin/automationmodetool"]]
    assert "App Management" in text and "keychain" in text
    if ready:
        assert "not required" in text
        assert "WARNING" not in text
    else:
        assert "WARNING" in text
        assert "enable-automationmode-without-authentication" in text


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.TimeoutExpired("automationmodetool", 5)])
def test_macos_preflight_reports_unavailable_query(monkeypatch, capsys, error):
    from carlo import production

    def unavailable(*args, **kwargs):
        raise error

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", unavailable)
    assert production.report_macos_ui_automation() is False
    assert "Could not verify" in capsys.readouterr().out


def test_macos_preflight_does_not_run_macos_commands_on_linux(monkeypatch, capsys):
    from carlo import production

    def unexpected(*args, **kwargs):
        pytest.fail("macOS tool was invoked on Linux")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(subprocess, "run", unexpected)
    assert production.report_macos_ui_automation() is True
    assert capsys.readouterr().out == ""


def test_production_check_includes_preflight_without_blocking_non_ui_projects(monkeypatch):
    from carlo import production

    calls = []
    monkeypatch.setattr(production, "validate_production_settings", lambda settings: calls.append("settings"))
    monkeypatch.setattr(production, "report_macos_ui_automation", lambda: calls.append("macos") or False, raising=False)
    production.main()
    assert calls == ["settings", "macos"]


def test_production_template_and_commands_are_complete() -> None:
    template = (ROOT / ".env.production.example").read_text()
    required = {
        "CARLO_DATABASE_URL",
        "CARLO_ARTIFACT_ROOT",
        "CARLO_APP_ORIGIN",
        "CARLO_FRONTEND_DIST",
        "CARLO_COOKIE_SECURE",
        "CARLO_BOOTSTRAP_ADMIN_USERNAME",
        "CARLO_BOOTSTRAP_ADMIN_PASSWORD",
        "CARLO_TELEGRAM_BOT_TOKEN",
        "CARLO_TELEGRAM_CHAT_ID",
        "CARLO_TELEGRAM_LEVEL",
        "CARLO_CREDENTIAL_ENCRYPTION_KEY",
        "CARLO_DIAGNOSTICS_TOKEN",
    }
    configured = {
        line.split("=", 1)[0]
        for line in template.splitlines()
        if line and not line.startswith("#")
    }
    assert required <= configured
    assert "CARLO_WORKTREE_ROOT" not in configured
    assert "CHANGE_ME" in template

    makefile = (ROOT / "Makefile").read_text()
    assert "prod-api:" in makefile
    prod_recipe = makefile.split("prod-api:", 1)[1].split("\n\n", 1)[0]
    assert "--reload" not in prod_recipe


def test_versioned_build_reserves_numbers_and_records_git_state(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    state = tmp_path / "state"
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run([
        "git", "-C", str(source), "-c", "user.name=CARLO test",
        "-c", "user.email=carlo-test@example.test", "commit", "-q", "--allow-empty", "-m", "Initial commit",
    ], check=True)
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "--short=12", "HEAD"], text=True).strip()
    command = ["/bin/bash", str(ROOT / "scripts" / "versioned-build.sh"), str(state), str(source)]
    print_metadata = [
        sys.executable, "-c",
        'import json, os; print(json.dumps({key: os.environ["VITE_CARLO_BUILD_" + key] '
        'for key in ("NUMBER", "REVISION", "DIRTY", "TIME")}))',
    ]

    clean = subprocess.check_output([*command, *print_metadata], text=True)
    assert clean.splitlines()[0] == "CARLO build #1"
    clean_metadata = json.loads(clean.splitlines()[1])
    assert clean_metadata["DIRTY"] == ""
    (source / "local.txt").write_text("Local edits")
    failed = subprocess.run([*command, "/usr/bin/false"], capture_output=True, text=True)
    assert failed.returncode == 1
    dirty = subprocess.check_output([*command, *print_metadata], text=True)
    dirty_metadata = json.loads(dirty.splitlines()[1])
    assert clean_metadata["NUMBER"] == "1"
    assert dirty_metadata["NUMBER"] == "3"
    assert dirty_metadata["DIRTY"] == "1"
    assert clean_metadata["REVISION"] == dirty_metadata["REVISION"] == revision
    assert dirty_metadata["TIME"].endswith("Z")


def test_deploy_is_cross_platform_and_unprivileged() -> None:
    makefile = (ROOT / "Makefile").read_text()
    deploy = (ROOT / "scripts" / "deploy.sh").read_text()
    runner = (ROOT / "scripts" / "carlo-service.sh").read_text()

    for target in ("deploy:", "status:", "logs:", "stop:", "undeploy:"):
        assert target in makefile
    assert "./scripts/deploy.sh stop" in makefile
    assert "    stop)" in deploy
    assert 'scripts/versioned-build.sh" "$state_root" "$CARLO_SOURCE_ROOT"' in deploy
    assert "        stop_services" in deploy
    assert "install-mac:" not in makefile
    assert "status-mac:" not in makefile
    assert "uninstall-mac:" not in makefile
    assert "sudo" not in deploy
    assert "/Library/LaunchDaemons" not in deploy
    assert "Darwin" in deploy
    assert "Linux" in deploy
    assert "Library/LaunchAgents" in deploy
    assert '<key>LimitLoadToSessionType</key><string>Aqua</string>' in deploy
    assert "com.carlo.service.plist" in deploy
    assert 'mac_agent_plist="$mac_plist_dir/com.carlo.agent.plist"' in deploy
    assert 'launchctl bootout "gui/$service_uid/com.carlo.agent"' in deploy
    assert "write_mac_plist com.carlo.service" in deploy
    assert "write_mac_plist com.carlo.api" not in deploy
    assert "write_mac_plist com.carlo.worker" not in deploy
    assert "systemctl --user" in deploy
    assert "journalctl --user" in deploy
    assert "carlo.service" in deploy
    assert "write_linux_unit service" in deploy
    assert "write_linux_unit api" not in deploy
    assert "write_linux_unit worker" not in deploy
    assert 'runner="$install_root/scripts/carlo-service.sh"' in deploy
    assert "run-service.sh" not in runner
    assert "~/.local" not in runner
    assert 'CARLO_STATE_ROOT' in runner
    assert "ensure_encryption_key" in deploy
    assert "ensure_secret CARLO_CREDENTIAL_ENCRYPTION_KEY -base64" in deploy
    assert "ensure_diagnostics_token" in deploy
    assert "ensure_secret CARLO_DIAGNOSTICS_TOKEN -hex" in deploy


def test_diagnostics_client_only_calls_the_local_task_api(tmp_path: Path) -> None:
    marker = tmp_path / "curl-arguments"
    curl = tmp_path / "curl"
    curl.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$CARLO_TEST_MARKER\"\nprintf '[]'\n")
    curl.chmod(0o755)
    config = tmp_path / ".env.production"
    config.write_text("CARLO_DIAGNOSTICS_TOKEN=secret\nCARLO_PORT=10808\n")
    script = ROOT / "scripts" / "task-diagnostics.sh"
    env = os.environ | {
        "CARLO_DIAGNOSTICS_CONFIG": str(config),
        "CARLO_CURL_BIN": str(curl),
        "CARLO_TEST_MARKER": str(marker),
    }

    result = subprocess.run(
        [script, "events", "PHOTODIGGER-12", "9"],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    arguments = marker.read_text().splitlines()
    assert arguments[-1] == (
        "http://127.0.0.1:10808/api/diagnostics/tasks/PHOTODIGGER-12/"
        "events?after=9&limit=1000"
    )
    assert subprocess.run(
        [script, "events", "../invalid"], env=env, capture_output=True
    ).returncode != 0


def test_carlo_service_stops_sibling_when_one_process_exits(tmp_path: Path) -> None:
    install_root = tmp_path / "install"
    scripts = install_root / "scripts"
    binaries = install_root / "backend" / ".venv" / "bin"
    scripts.mkdir(parents=True)
    binaries.mkdir(parents=True)
    runner = scripts / "carlo-service.sh"
    runner.write_bytes((ROOT / "scripts" / "carlo-service.sh").read_bytes())
    runner.chmod(0o755)
    (binaries / "uvicorn").write_text("#!/bin/sh\nsleep 0.2\nexit 7\n")
    (binaries / "python").write_text(
        "#!/bin/sh\n"
        "trap 'echo stopped > \"$CARLO_TEST_MARKER\"; exit 0' TERM INT\n"
        "while :; do sleep 0.1; done\n"
    )
    (binaries / "uvicorn").chmod(0o755)
    (binaries / "python").chmod(0o755)
    config_root = tmp_path / "carlo"
    config_root.mkdir()
    (config_root / ".env.production").write_text("")
    marker = tmp_path / "worker-stopped"
    env = os.environ | {
        "XDG_CONFIG_HOME": str(tmp_path),
        "CARLO_STATE_ROOT": str(tmp_path / "state"),
        "CARLO_TEST_MARKER": str(marker),
    }

    result = subprocess.run(
        [runner, "service"], env=env, capture_output=True, text=True, timeout=5
    )

    assert result.returncode != 0
    assert marker.read_text().strip() == "stopped"


def test_carlo_service_forces_stubborn_child_to_stop(tmp_path: Path) -> None:
    install_root = tmp_path / "install"
    scripts = install_root / "scripts"
    binaries = install_root / "backend" / ".venv" / "bin"
    scripts.mkdir(parents=True)
    binaries.mkdir(parents=True)
    runner = scripts / "carlo-service.sh"
    runner.write_bytes((ROOT / "scripts" / "carlo-service.sh").read_bytes())
    runner.chmod(0o755)
    (binaries / "uvicorn").write_text("#!/bin/sh\nsleep 0.2\nexit 7\n")
    child_pid = tmp_path / "child-pid"
    (binaries / "python").write_text(
        "#!/bin/sh\n"
        "echo $$ > \"$CARLO_TEST_CHILD_PID\"\n"
        "trap '' TERM INT\n"
        "while :; do sleep 0.1; done\n"
    )
    (binaries / "uvicorn").chmod(0o755)
    (binaries / "python").chmod(0o755)
    config_root = tmp_path / "carlo"
    config_root.mkdir()
    (config_root / ".env.production").write_text("")
    env = os.environ | {
        "XDG_CONFIG_HOME": str(tmp_path),
        "CARLO_STATE_ROOT": str(tmp_path / "state"),
        "CARLO_TEST_CHILD_PID": str(child_pid),
    }
    process = subprocess.Popen(
        [runner, "service"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        process.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        raise

    assert process.returncode != 0
    with pytest.raises(ProcessLookupError):
        os.kill(int(child_pid.read_text()), 0)


def test_carlo_service_preserves_configured_artifact_root(tmp_path: Path) -> None:
    install_root = tmp_path / "install"
    scripts = install_root / "scripts"
    binaries = install_root / "backend" / ".venv" / "bin"
    scripts.mkdir(parents=True)
    binaries.mkdir(parents=True)
    runner = scripts / "carlo-service.sh"
    runner.write_bytes((ROOT / "scripts" / "carlo-service.sh").read_bytes())
    runner.chmod(0o755)
    marker = tmp_path / "artifact-root"
    (binaries / "python").write_text(
        "#!/bin/sh\nprintf '%s' \"$CARLO_ARTIFACT_ROOT\" > \"$CARLO_TEST_MARKER\"\n"
    )
    (binaries / "python").chmod(0o755)
    config_root = tmp_path / "config" / "carlo"
    config_root.mkdir(parents=True)
    configured = tmp_path / "configured-artifacts"
    (config_root / ".env.production").write_text(
        f"CARLO_ARTIFACT_ROOT={configured}\n"
    )

    result = subprocess.run(
        [runner, "check"],
        env=os.environ
        | {
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "CARLO_STATE_ROOT": str(tmp_path / "state"),
            "CARLO_TEST_MARKER": str(marker),
        },
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert marker.read_text() == str(configured)


def test_production_validation_rejects_placeholders_and_missing_build(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="CARLO_APP_ORIGIN"):
        validate_production_settings(
            Settings(app_origin="http://VPN_IP_OR_HOSTNAME:8000")
        )

    settings = Settings(
        app_origin="http://100.64.0.10:8000",
        artifact_root=str(tmp_path / "artifacts"),
        frontend_dist=str(tmp_path / "missing-dist"),
    )
    with pytest.raises(ValueError, match="frontend build"):
        validate_production_settings(settings)

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("CARLO")
    with pytest.raises(ValueError, match="CARLO_CREDENTIAL_ENCRYPTION_KEY"):
        validate_production_settings(
            Settings(
                app_origin="http://100.64.0.10:8000",
                artifact_root=str(tmp_path / "artifacts"),
                frontend_dist=str(dist),
            )
        )
    with pytest.raises(ValueError, match="CARLO_DIAGNOSTICS_TOKEN"):
        validate_production_settings(
            Settings(
                app_origin="http://100.64.0.10:8000",
                artifact_root=str(tmp_path / "artifacts"),
                frontend_dist=str(dist),
                credential_encryption_key=base64.b64encode(b"k" * 32).decode(),
            )
        )
    validate_production_settings(
        Settings(
            app_origin="http://100.64.0.10:8000",
            artifact_root=str(tmp_path / "artifacts"),
            frontend_dist=str(dist),
            credential_encryption_key=base64.b64encode(b"k" * 32).decode(),
            diagnostics_token="diagnostic-secret",
        )
    )
