import importlib
import importlib.util
import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest


@pytest.fixture
def profile_model():
    from carlo.provider import ResolvedModel

    return ResolvedModel(
        model_provider_id=1,
        available_model_id=2,
        provider_slug="catalog-provider",
        base_url="https://model.example/v1",
        api="openai-completions",
        external_id="catalog-model",
        display_name="Catalog model",
        api_key="private-credential",
        compatibility={"supportsDeveloperRole": False},
        input_modalities=("text", "image"),
        reasoning=True,
        context_window=65_536,
        max_tokens=16_384,
        compaction_enabled=True,
        reserve_tokens=16_384,
        keep_recent_tokens=13_107,
        sampling_params={"temperature": 0.5},
        pricing={"input": 1, "output": 2},
        pricing_source="catalog",
    )


def _execution_configuration(model):
    model_configuration = asdict(model)
    del model_configuration["api_key"]
    return {
        "runtime": "pi",
        "role": "implementation",
        "profile_id": 7,
        "effort": "high",
        "tools": ["read", "bash"],
        "model": model_configuration,
    }


def test_pi_runtime_records_complete_execution_configuration(tmp_path, profile_model):
    import hashlib

    from carlo.pi_runtime import PiRuntimeSnapshotBuilder

    configuration = _execution_configuration(profile_model)
    snapshot = PiRuntimeSnapshotBuilder(tmp_path).materialize(
        "profile-job", profile_model, execution_configuration=configuration,
    )

    manifest = json.loads((snapshot.agent_dir / "manifest.json").read_text())
    assert manifest["configuration"] == json.loads(json.dumps(configuration))
    assert manifest["configuration_id"] == hashlib.sha256(
        json.dumps(configuration, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert manifest["api"] == "openai-completions"
    assert manifest["compatibility"] == {"supportsDeveloperRole": False}
    assert manifest["reasoning"] is True
    assert manifest["sampling_params"] == {"temperature": 0.5}
    assert manifest["input_modalities"] == ["text", "image"]
    assert manifest["pricing"] == {"input": 1, "output": 2}
    assert manifest["pricing_source"] == "catalog"
    assert "private-credential" not in "".join(
        file.read_text() for file in snapshot.agent_dir.iterdir() if file.is_file()
    )


@pytest.mark.parametrize("full_configuration", [False, True])
def test_pi_runtime_manifest_redacts_credentials_in_metadata(
    tmp_path, profile_model, full_configuration,
):
    from carlo.agent_activity import public_metadata
    from carlo.pi_runtime import PiRuntimeSnapshotBuilder
    from carlo.provider import ResolvedPiPackage

    model = replace(
        profile_model,
        base_url="https://url-user:url-password@model.example/v1?api_key=query-private&region=eu",
        compatibility={
            "headers": {"X-Api-Key": "header-private", "X-Custom-Auth": "custom-private"},
            "supportsDeveloperRole": False,
        },
        sampling_params={"temperature": 0.5, "access_token": "sampling-private"},
    )
    package = ResolvedPiPackage(
        1, "git:skills", "git:https://git-user:git-password@repo.example/skills?token=git-private",
        "abc", str(tmp_path), {},
    )
    configuration = public_metadata(_execution_configuration(model)) if full_configuration else None
    snapshot = PiRuntimeSnapshotBuilder(tmp_path / "runtime").materialize(
        "metadata-job", model, (package,), execution_configuration=configuration,
    )
    manifest = (snapshot.agent_dir / "manifest.json").read_text()

    for credential in (
        "url-user", "url-password", "query-private", "header-private", "custom-private",
        "sampling-private", "git-user", "git-password", "git-private",
    ):
        assert credential not in manifest
    assert snapshot.manifest["base_url"] == "https://model.example/v1?region=eu"
    assert snapshot.manifest["compatibility"]["supportsDeveloperRole"] is False
    assert snapshot.manifest["sampling_params"] == {"temperature": 0.5}


def test_pi_runtime_resumes_full_snapshot_without_rewriting_files(tmp_path, profile_model):
    from carlo.pi_runtime import PiRuntimeSnapshotBuilder

    project = tmp_path / "project"
    project.mkdir()
    builder = PiRuntimeSnapshotBuilder(tmp_path / "runtime")
    configuration = _execution_configuration(profile_model)
    snapshot = builder.materialize(
        "profile-job", profile_model, project=project,
        execution_configuration=configuration,
    )
    files = {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in snapshot.agent_dir.rglob("*") if path.is_file()
    }

    resumed = builder.materialize(
        "profile-job", replace(profile_model, api_key="rotated-credential"),
        project=project, execution_configuration=configuration,
    )

    assert resumed.environment["CARLO_PI_MODEL_API_KEY"] == "rotated-credential"
    assert resumed.environment["CARLO_COMMAND_RUNNER"] == str(
        snapshot.agent_dir / "bin" / "carlo-command-runner.py"
    )
    assert resumed.manifest == snapshot.manifest
    for path, (content, modified) in files.items():
        assert path.read_bytes() == content
        assert path.stat().st_mtime_ns == modified


def test_pi_runtime_full_snapshot_can_refresh_keyless_credentials(tmp_path, profile_model):
    from carlo.pi_runtime import PiRuntimeSnapshotBuilder

    builder = PiRuntimeSnapshotBuilder(tmp_path)
    model = replace(profile_model, api_key=None)
    configuration = _execution_configuration(model)
    snapshot = builder.materialize("profile-job", model, execution_configuration=configuration)
    definition = json.loads((snapshot.agent_dir / "models.json").read_text())
    configured_key = definition["providers"]["catalog-provider"]["apiKey"]

    assert configured_key == "$CARLO_PI_MODEL_API_KEY"
    assert snapshot.environment["CARLO_PI_MODEL_API_KEY"] == "carlo-keyless"
    resumed = builder.materialize(
        "profile-job", replace(model, api_key="new-credential"),
        execution_configuration=configuration,
    )
    assert resumed.environment[configured_key[1:]] == "new-credential"


def test_pi_runtime_full_snapshot_cannot_be_downgraded_to_legacy(tmp_path, profile_model):
    from carlo.pi_runtime import PiRuntimeSnapshotBuilder

    builder = PiRuntimeSnapshotBuilder(tmp_path)
    builder.materialize(
        "profile-job", profile_model,
        execution_configuration=_execution_configuration(profile_model),
    )
    with pytest.raises(ValueError, match="execution profile.*changed.*new job/session"):
        builder.materialize("profile-job", profile_model)


@pytest.mark.parametrize("change", ["project", "read_paths", "missing_runner"])
def test_pi_runtime_rejects_changed_sandbox_resources(tmp_path, profile_model, change):
    from carlo.pi_runtime import PiRuntimeSnapshotBuilder

    project = tmp_path / "project"
    project.mkdir()
    builder = PiRuntimeSnapshotBuilder(tmp_path / "runtime")
    configuration = _execution_configuration(profile_model)
    snapshot = builder.materialize(
        "profile-job", profile_model, project=project,
        execution_configuration=configuration,
    )
    read_paths = ()
    if change == "project":
        project = tmp_path / "different-project"
        project.mkdir()
    elif change == "read_paths":
        read_paths = (tmp_path / "extra-secrets",)
    else:
        (snapshot.agent_dir / "bin" / "carlo-command-runner.py").unlink()

    with pytest.raises(ValueError, match="execution profile.*changed.*new job/session"):
        builder.materialize(
            "profile-job", profile_model, project=project, read_paths=read_paths,
            execution_configuration=configuration,
        )


@pytest.mark.parametrize("change", ["effort", "model", "sandbox", "profile_name"])
def test_pi_runtime_rejects_changes_within_full_session(tmp_path, profile_model, change):
    from carlo.pi_runtime import PiRuntimeSnapshotBuilder
    from carlo.provider import ResolvedPiPackage

    builder = PiRuntimeSnapshotBuilder(tmp_path / "runtime")
    configuration = _execution_configuration(profile_model)
    if change == "profile_name":
        configuration = {**configuration, "role": "escalation"}
    sandbox = ResolvedPiPackage(1, "npm:pi-sandbox", "npm:pi-sandbox", "1", str(tmp_path), {})
    snapshot = builder.materialize(
        "profile-job", profile_model, (sandbox,), execution_configuration=configuration,
    )
    old_manifest = (snapshot.agent_dir / "manifest.json").read_bytes()
    if change == "effort":
        configuration = {**configuration, "effort": "low"}
    elif change == "model":
        profile_model = replace(profile_model, context_window=131_072)
    elif change == "profile_name":
        configuration = {**configuration, "role": "advisor"}
    else:
        sandbox = replace(sandbox, version="2")

    with pytest.raises(ValueError, match="execution profile.*changed.*new job/session"):
        builder.materialize(
            "profile-job", profile_model, (sandbox,),
            execution_configuration=configuration,
        )

    assert (snapshot.agent_dir / "manifest.json").read_bytes() == old_manifest
    fresh = builder.materialize(
        "new-profile-job", profile_model, (sandbox,),
        execution_configuration=configuration,
    )
    assert fresh.manifest["configuration"] == json.loads(json.dumps(configuration))
    assert (snapshot.agent_dir / "manifest.json").read_bytes() == old_manifest


def test_pi_runtime_requires_fresh_session_for_legacy_snapshot(tmp_path, profile_model):
    from carlo.pi_runtime import PiRuntimeSnapshotBuilder

    builder = PiRuntimeSnapshotBuilder(tmp_path)
    snapshot = builder.materialize("legacy-job", profile_model)
    files = {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in snapshot.agent_dir.rglob("*") if path.is_file()
    }
    configuration = _execution_configuration(profile_model)

    with pytest.raises(ValueError, match="legacy Pi session.*new job/session"):
        builder.materialize(
            "legacy-job", profile_model,
            execution_configuration=configuration,
        )

    fresh = builder.materialize(
        "new-full-job", profile_model, execution_configuration=configuration,
    )
    assert fresh.manifest["configuration"] == json.loads(json.dumps(configuration))
    for path, (content, modified) in files.items():
        assert path.read_bytes() == content
        assert path.stat().st_mtime_ns == modified


def test_pi_runtime_snapshot_is_isolated_atomic_and_secret_free(tmp_path: Path) -> None:
    assert importlib.util.find_spec("carlo.pi_runtime") is not None, (
        "managed Pi snapshots are missing"
    )
    runtime = importlib.import_module("carlo.pi_runtime")
    provider = importlib.import_module("carlo.provider")
    assert hasattr(provider, "ResolvedModel"), "resolved model contract is missing"
    resolved = provider.ResolvedModel(
        model_provider_id=1,
        available_model_id=2,
        provider_slug="omlx",
        base_url="http://127.0.0.1:11435/v1",
        api="openai-completions",
        external_id="qwen",
        display_name="Qwen local",
        api_key="omlx-local",
        compatibility={"supportsDeveloperRole": False},
        input_modalities=("text",),
        reasoning=True,
        context_window=65_536,
        max_tokens=16_384,
        compaction_enabled=True,
        reserve_tokens=16_384,
        keep_recent_tokens=13_107,
    )

    snapshot = runtime.PiRuntimeSnapshotBuilder(tmp_path / "runtime").materialize(
        "DIMMELA-1-implementation-1", resolved
    )

    assert snapshot.model_pattern == "omlx/qwen"
    assert snapshot.environment == {"CARLO_PI_MODEL_API_KEY": "omlx-local"}
    assert snapshot.agent_dir == tmp_path / "runtime" / "DIMMELA-1-implementation-1"
    models = json.loads((snapshot.agent_dir / "models.json").read_text())
    assert models["providers"]["omlx"]["apiKey"] == "$CARLO_PI_MODEL_API_KEY"
    assert models["providers"]["omlx"]["models"][0]["contextWindow"] == 65_536
    settings = json.loads((snapshot.agent_dir / "settings.json").read_text())
    assert settings == {
        "compaction": {
            "enabled": True,
            "reserveTokens": 16_384,
            "keepRecentTokens": 13_107,
        }
    }
    sandbox = json.loads((snapshot.agent_dir / "sandbox.json").read_text())
    assert sandbox == {
        "enabled": True,
        "sandboxUserShell": True,
        "permissionPromptTimeoutSeconds": 1,
        "allowBrowserProcess": False,
        "network": {
            "allowedDomains": ["*"],
            "deniedDomains": [],
        },
        "filesystem": {
            "denyRead": [
                "/Users",
                "/home",
                "/tmp",
                "/private/tmp",
                "/Volumes",
                "/usr/local/var/carlo",
                str(tmp_path / "pi-subscriptions"),
            ],
            "allowRead": ["."],
            "allowWrite": ["."],
            "denyWrite": [".pi/sandbox.json", str(tmp_path / "pi-subscriptions")],
        },
    }
    assert "omlx-local" not in "".join(
        file.read_text() for file in snapshot.agent_dir.iterdir() if file.is_file()
    )
    assert not list(snapshot.agent_dir.glob(".tmp-*"))
    assert snapshot.manifest["context_window"] == 65_536
    assert "api_key" not in snapshot.manifest


    frozen_root = tmp_path / "frozen-package"
    sandbox_root = tmp_path / "sandbox-package"
    frozen_root.mkdir()
    sandbox_root.mkdir()
    frozen = provider.ResolvedPiPackage(
        9, "npm:frozen", "npm:frozen", "2.0.0", str(frozen_root), {"skills": ["frozen"]}
    )
    current_sandbox = provider.ResolvedPiPackage(
        10, "npm:pi-sandbox", "npm:pi-sandbox", "1.0.0", str(sandbox_root), {}
    )
    resumed_runtime = runtime.PiRuntimeSnapshotBuilder(tmp_path / "resumed-runtime")
    resumed_runtime.materialize(
        "DIMMELA-1-implementation-1", resolved, (frozen,)
    )
    resumed = resumed_runtime.materialize(
        "DIMMELA-1-implementation-1", resolved, (current_sandbox,)
    )
    assert resumed.packages == (frozen, current_sandbox)

    updated_sandbox = provider.ResolvedPiPackage(
        11, "npm:pi-sandbox", "npm:pi-sandbox", "2.0.0", str(sandbox_root), {}
    )
    resumed = resumed_runtime.materialize(
        "DIMMELA-1-implementation-1", resolved, (updated_sandbox,)
    )
    assert resumed.packages == (frozen, updated_sandbox)
    assert resumed_runtime.materialize(
        "DIMMELA-1-implementation-1", resolved
    ).packages == (frozen, updated_sandbox)


def test_pi_runtime_can_expose_full_131k_window_and_disable_thinking(tmp_path: Path) -> None:
    from carlo.pi_runtime import PiRuntimeSnapshotBuilder
    from carlo.provider import ResolvedModel

    model = ResolvedModel(
        model_provider_id=1,
        available_model_id=608,
        provider_slug="omlx",
        base_url="http://127.0.0.1:11435/v1",
        api="openai-completions",
        external_id="Qwen3.8-27B-4bit",
        display_name="Qwen local",
        api_key=None,
        compatibility={},
        input_modalities=("text",),
        reasoning=False,
        context_window=131_072,
        max_tokens=8_192,
        compaction_enabled=True,
        reserve_tokens=8_192,
        keep_recent_tokens=26_214,
        context_window_percent=100,
        sampling_params={"chat_template_kwargs": {"enable_thinking": False}},
    )

    snapshot = PiRuntimeSnapshotBuilder(tmp_path).materialize("CAR-1-implementation-1", model)
    definition = json.loads((snapshot.agent_dir / "models.json").read_text())["providers"]["omlx"]["models"][0]
    assert definition["contextWindow"] == 131_072
    assert definition["samplingParams"] == {"chat_template_kwargs": {"enable_thinking": False}}
    settings = json.loads((snapshot.agent_dir / "settings.json").read_text())
    assert definition["contextWindow"] - settings["compaction"]["reserveTokens"] == 122_880


def test_pi_runtime_cleanup_only_removes_its_temporary_files(tmp_path: Path) -> None:
    runtime = importlib.import_module("carlo.pi_runtime")
    root = tmp_path / "runtime"
    root.mkdir()
    temporary = root / ".tmp-models.json-stale"
    snapshot = root / "completed-session"
    temporary.write_text("partial")
    snapshot.mkdir()
    (snapshot / "manifest.json").write_text("{}")

    runtime.PiRuntimeSnapshotBuilder(root).cleanup_temporary_files()

    assert not temporary.exists()
    assert (snapshot / "manifest.json").exists()


def test_pi_runtime_allows_resolved_packages_read_only(tmp_path: Path) -> None:
    runtime = importlib.import_module("carlo.pi_runtime")
    provider = importlib.import_module("carlo.provider")
    package_root = tmp_path / "managed-package"
    package_root.mkdir()
    model = provider.ResolvedModel(
        model_provider_id=1,
        available_model_id=2,
        provider_slug="omlx",
        base_url="http://127.0.0.1:11435/v1",
        api="openai-completions",
        external_id="qwen",
        display_name="Qwen local",
        api_key="",
        compatibility={},
        input_modalities=("text",),
        reasoning=True,
        context_window=65_536,
        max_tokens=16_384,
        compaction_enabled=True,
        reserve_tokens=16_384,
        keep_recent_tokens=13_107,
    )
    package = provider.ResolvedPiPackage(
        1, "git:skills", "git:skills", "abc", str(package_root), {"skills": ["tdd"]}
    )

    snapshot = runtime.PiRuntimeSnapshotBuilder(tmp_path / "runtime").materialize(
        "CAR-1-implementation-1", model, (package,)
    )
    filesystem = json.loads((snapshot.agent_dir / "sandbox.json").read_text())[
        "filesystem"
    ]

    assert filesystem["allowRead"] == [".", str(package_root.resolve())]
    assert filesystem["allowWrite"] == ["."]


def test_pi_runtime_sandboxes_to_absolute_project_and_reads_gitconfig(
    tmp_path: Path, monkeypatch,
) -> None:
    runtime = importlib.import_module("carlo.pi_runtime")
    provider = importlib.import_module("carlo.provider")
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    user_temp = tmp_path / "user-temp"
    user_temp.mkdir()
    monkeypatch.setattr(runtime.Path, "home", lambda: home)
    monkeypatch.setattr(runtime.tempfile, "gettempdir", lambda: str(user_temp))
    model = provider.ResolvedModel(
        model_provider_id=1,
        available_model_id=2,
        provider_slug="omlx",
        base_url="http://127.0.0.1:11435/v1",
        api="openai-completions",
        external_id="qwen",
        display_name="Qwen",
        api_key=None,
        compatibility={},
        input_modalities=("text",),
        reasoning=True,
        context_window=65_536,
        max_tokens=16_384,
        compaction_enabled=True,
        reserve_tokens=16_384,
        keep_recent_tokens=13_107,
    )

    snapshot = runtime.PiRuntimeSnapshotBuilder(tmp_path / "runtime").materialize(
        "CAR-1-implementation-1", model, project=project
    )
    filesystem = json.loads((snapshot.agent_dir / "sandbox.json").read_text())[
        "filesystem"
    ]

    assert filesystem["allowRead"] == [
        str(project.resolve()), str(home / ".gitconfig"), str(snapshot.agent_dir / "bin"),
    ]
    assert filesystem["allowWrite"] == [str(project.resolve()), str(user_temp.resolve())]


def test_pi_runtime_grants_xcode_paths_only_for_macos_xcode_projects(
    tmp_path: Path, monkeypatch,
) -> None:
    runtime = importlib.import_module("carlo.pi_runtime")
    provider = importlib.import_module("carlo.provider")
    project = tmp_path / "project"
    project.mkdir()
    (project / "PhotoDigger.xcodeproj").mkdir()
    home = tmp_path / "home"
    home.mkdir()
    user_temp = tmp_path / "user-temp"
    user_temp.mkdir()
    monkeypatch.setattr(runtime.sys, "platform", "darwin")
    monkeypatch.setattr(runtime.Path, "home", lambda: home)
    monkeypatch.setattr(runtime.tempfile, "gettempdir", lambda: str(user_temp))
    model = provider.ResolvedModel(
        model_provider_id=1,
        available_model_id=2,
        provider_slug="omlx",
        base_url="http://127.0.0.1:11435/v1",
        api="openai-completions",
        external_id="qwen",
        display_name="Qwen",
        api_key=None,
        compatibility={},
        input_modalities=("text",),
        reasoning=True,
        context_window=65_536,
        max_tokens=16_384,
        compaction_enabled=True,
        reserve_tokens=16_384,
        keep_recent_tokens=13_107,
    )

    snapshot = runtime.PiRuntimeSnapshotBuilder(tmp_path / "runtime").materialize(
        "CAR-1-implementation-1", model, project=project
    )
    sandbox = json.loads((snapshot.agent_dir / "sandbox.json").read_text())
    filesystem = sandbox["filesystem"]

    developer = home / "Library" / "Developer"
    core_simulator_logs = home / "Library" / "Logs" / "CoreSimulator"
    assert filesystem["allowRead"] == [
        str(project.resolve()),
        str(home / ".gitconfig"),
        "/Applications/Xcode.app",
        str(developer),
        str(core_simulator_logs),
        str(snapshot.agent_dir / "bin"),
    ]
    assert filesystem["allowWrite"] == [
        str(project.resolve()),
        str(user_temp.resolve()),
        str(developer / "Xcode" / "DerivedData"),
        str(developer / "CoreSimulator"),
        str(core_simulator_logs),
    ]
    assert sandbox["network"]["allowMachLookup"] == [
        "com.apple.testmanagerd.control"
    ]
    assert sandbox["allowPty"] is True
    wrapper = snapshot.agent_dir / "bin" / "xcodebuild"
    assert wrapper.stat().st_mode & 0o111
    assert "'OTHER_SWIFT_FLAGS=$(inherited) -disable-sandbox'" in wrapper.read_text()
    assert 'CLANG_MODULE_CACHE_PATH="$PWD/.carlo/xcode-cache/clang"' in wrapper.read_text()
    assert 'SWIFT_MODULE_CACHE_PATH="$PWD/.carlo/xcode-cache/swift"' in wrapper.read_text()
    assert snapshot.environment["PATH"].split(":", 1)[0] == str(wrapper.parent)


def test_pi_runtime_allows_extra_paths_read_only(tmp_path: Path) -> None:
    runtime = importlib.import_module("carlo.pi_runtime")
    provider = importlib.import_module("carlo.provider")
    project = tmp_path / "project"
    project.mkdir()
    uploads = tmp_path / "uploads"
    model = provider.ResolvedModel(
        model_provider_id=1,
        available_model_id=2,
        provider_slug="omlx",
        base_url="http://127.0.0.1:11435/v1",
        api="openai-completions",
        external_id="qwen",
        display_name="Qwen",
        api_key=None,
        compatibility={},
        input_modalities=("text",),
        reasoning=True,
        context_window=65_536,
        max_tokens=16_384,
        compaction_enabled=True,
        reserve_tokens=16_384,
        keep_recent_tokens=13_107,
    )

    snapshot = runtime.PiRuntimeSnapshotBuilder(tmp_path / "runtime").materialize(
        "CAR-1-implementation-1", model, project=project, read_paths=(uploads,)
    )
    filesystem = json.loads((snapshot.agent_dir / "sandbox.json").read_text())[
        "filesystem"
    ]

    assert str(uploads.resolve()) in filesystem["allowRead"]
    assert str(uploads.resolve()) not in filesystem["allowWrite"]


def test_pi_runtime_advertises_image_input_for_openai_gpt_models(tmp_path: Path) -> None:
    runtime = importlib.import_module("carlo.pi_runtime")
    provider = importlib.import_module("carlo.provider")
    model = provider.ResolvedModel(
        model_provider_id=1,
        available_model_id=2,
        provider_slug="openai",
        base_url="https://api.openai.com/v1",
        api="openai-responses",
        external_id="gpt-5.6-sol",
        display_name="GPT",
        api_key=None,
        compatibility={},
        input_modalities=("text",),
        reasoning=True,
        context_window=65_536,
        max_tokens=16_384,
        compaction_enabled=True,
        reserve_tokens=16_384,
        keep_recent_tokens=13_107,
    )

    snapshot = runtime.PiRuntimeSnapshotBuilder(tmp_path / "runtime").materialize(
        "discovery-1", model
    )
    configured = json.loads((snapshot.agent_dir / "models.json").read_text())

    assert configured["providers"]["openai"]["models"][0]["input"] == [
        "text",
        "image",
    ]
    assert snapshot.manifest["input_modalities"] == ["text", "image"]


def test_pi_runtime_uses_non_secret_placeholder_for_keyless_provider(
    tmp_path: Path,
) -> None:
    runtime = importlib.import_module("carlo.pi_runtime")
    provider = importlib.import_module("carlo.provider")
    model = provider.ResolvedModel(
        model_provider_id=1,
        available_model_id=2,
        provider_slug="omlx",
        base_url="http://127.0.0.1:11435/v1",
        api="openai-completions",
        external_id="qwen",
        display_name="Qwen",
        api_key=None,
        compatibility={},
        input_modalities=("text",),
        reasoning=True,
        context_window=65_536,
        max_tokens=16_384,
        compaction_enabled=True,
        reserve_tokens=16_384,
        keep_recent_tokens=13_107,
    )

    snapshot = runtime.PiRuntimeSnapshotBuilder(tmp_path).materialize("keyless", model)

    assert snapshot.environment == {}
    configured = json.loads((snapshot.agent_dir / "models.json").read_text())
    assert configured["providers"]["omlx"]["apiKey"] == "carlo-keyless"
