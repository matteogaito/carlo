from carlo.agent_activity import agent_selection
from carlo.provider import AgentProfile
from carlo.agent_activity import execution_configuration, configuration_id, summarize_agent_executions
from dataclasses import replace
from tests.test_provider import _resolved_model


def test_selection_includes_actual_profile_without_model_secrets():
    from types import SimpleNamespace

    model = SimpleNamespace(provider_slug="omlx", external_id="qwen", api_key="private")
    profile = AgentProfile("coder-expert", None, "high", (), (), model, profile_id=8)
    selection = agent_selection(profile, "task-expert-1")
    assert {key: selection[key] for key in ("profile", "profile_id", "provider", "model", "session_id")} == {
        "profile": "coder-expert", "profile_id": 8,
        "provider": "omlx", "model": "qwen", "session_id": "task-expert-1",
    }
    assert "private" not in str(selection)


def test_subscription_evidence_redacts_the_store_and_preserves_existing_api_fingerprints():
    from dataclasses import asdict
    from types import SimpleNamespace

    model = SimpleNamespace(**asdict(_resolved_model()))
    profile = AgentProfile("advisor", None, "high", (), (), model)
    api = execution_configuration(profile)
    assert model.billing_mode == "api" and model.auth_connection is None
    assert "billing_mode" not in api["model"] and "auth_connection" not in api["model"]
    subscribed = replace(_resolved_model(), billing_mode="subscription", auth_connection="account-1", credential_path="/private/auth.json")
    config = execution_configuration(replace(profile, resolved_model=subscribed))
    assert config["model"]["billing_mode"] == "subscription"
    assert config["model"]["auth_connection"] == "account-1"
    assert "credential_path" not in config["model"]
    other = execution_configuration(replace(profile, resolved_model=replace(subscribed, auth_connection="account-2")))
    assert configuration_id(config) != configuration_id(other)


def test_effective_profile_fingerprint_is_complete_stable_and_secret_free():
    profile = AgentProfile("advisor", None, "high", ("read",), ("carlo-runtime",),
        replace(_resolved_model(), base_url="https://user:password@models.test/v1?api_key=private",
                compatibility={"headers": {"Authorization": "private"}}),
        profile_id=9, permissions={"tools": ["read"]},
        context_policy={"reserve_tokens": 16384}, execution_policy={"max_tool_calls": 10})
    config = execution_configuration(profile)
    assert config["effort"] == "high"
    assert config["permissions"] == {"tools": ["read"]}
    assert config["model"]["context_window"] == 65536
    assert config["execution_policy"] == {"max_tool_calls": 10}
    assert config["model"]["base_url"] == "https://models.test/v1"
    assert "private" not in str(config) and "secret-local-key" not in str(config)
    assert configuration_id(config) == configuration_id(dict(reversed(list(config.items()))))
    assert configuration_id(config) != configuration_id(execution_configuration(replace(profile, effort="low")))


def test_execution_metrics_deduplicate_jobs_and_separate_runtime_outcome():
    records = [
        {"task_id": "T-1", "session_id": "one", "profile": "implementation", "provider": "p", "model": "m", "outcome": "failed", "duration_seconds": 3, "retry": False},
        {"task_id": "T-1", "session_id": "two", "profile": "implementation", "provider": "p", "model": "m", "outcome": "completed", "duration_seconds": 5, "retry": True},
    ]
    summary = summarize_agent_executions([*records, records[0]])
    assert (summary["jobs"], summary["completed"], summary["failed"], summary["duration_seconds"]) == (2, 1, 1, 8)
    assert summary["by_profile"][0]["retries"] == 1
