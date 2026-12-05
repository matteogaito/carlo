import pytest

from carlo.execution_policy import normalize_execution_policy


def test_execution_policy_preserves_inherited_limits_and_normalizes_cost() -> None:
    assert normalize_execution_policy({}) == {}
    assert normalize_execution_policy({
        "max_attempts": 3, "max_escalations": 0, "max_tool_calls": 10,
        "max_cost_usd": "0.0100",
    }) == {
        "max_attempts": 3, "max_escalations": 0, "max_tool_calls": 10,
        "max_cost_usd": "0.01",
    }


@pytest.mark.parametrize("policy", [
    None, [], {"unknown": 1}, {"max_attempts": 0}, {"max_attempts": True},
    {"max_attempts": "3"}, {"max_escalations": -1}, {"max_tool_calls": 1.5},
    {"max_tool_calls": None}, {"max_cost_usd": 1}, {"max_cost_usd": True},
    {"max_cost_usd": "NaN"}, {"max_cost_usd": "Infinity"},
    {"max_cost_usd": "-1"}, {"max_cost_usd": "0"}, {"max_cost_usd": ""},
    {"max_cost_usd": "1e999999999"}, {"max_cost_usd": "1_000"},
    {"max_cost_usd": " 1 "},
    {"max_cost_usd": "1" * 65},
])
def test_execution_policy_rejects_invalid_limits(policy: object) -> None:
    with pytest.raises(ValueError):
        normalize_execution_policy(policy)


def test_profile_update_validates_policy_without_resetting_omitted_values() -> None:
    from carlo.api import ProfileUpdate

    assert "execution_policy" not in ProfileUpdate(effort="high").model_fields_set
    assert ProfileUpdate(execution_policy={"max_cost_usd": "2.00"}).execution_policy == {"max_cost_usd": "2"}
    for value in (None, {"max_attempts": True}, {"unexpected": 4}):
        with pytest.raises(ValueError):
            ProfileUpdate(execution_policy=value)
