from carlo.agent_activity import agent_selection
from carlo.provider import AgentProfile


def test_selection_includes_actual_profile_without_model_secrets():
    from types import SimpleNamespace

    model = SimpleNamespace(provider_slug="omlx", external_id="qwen", api_key="private")
    profile = AgentProfile("coder-expert", None, "high", (), (), model, profile_id=8)
    assert agent_selection(profile, "task-expert-1") == {
        "profile": "coder-expert", "profile_id": 8,
        "provider": "omlx", "model": "qwen", "session_id": "task-expert-1",
    }
