import json
import subprocess
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from carlo import model_usage
from carlo.model_usage import model_pricing, model_usage_event, recover_model_usage, summarize_model_usage
from carlo.provider import AgentProfile
from tests.test_provider import _resolved_model


@pytest.fixture(autouse=True)
def offline_catalog_lookup(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=""))
    cached = getattr(model_usage, "_npm_global_root", None)
    if cached:
        cached.cache_clear()
    yield
    if cached:
        cached.cache_clear()


def test_pricing_uses_exact_chat_model_and_preserves_context_tiers(tmp_path, monkeypatch):
    executable = tmp_path / "dist/bundle/pi"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    monkeypatch.setenv("CARLO_PI_EXECUTABLE", str(executable))
    catalog = tmp_path / "node_modules/@earendil-works/pi-ai/dist/providers/data/openai.json"
    catalog.parent.mkdir(parents=True)
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5,
               "tiers": [{"inputTokensAbove": 272000, "input": 4, "output": 15}]}
    catalog.write_text(json.dumps({"responses": {
        "chat:example": {"id": "example", "type": "chat", "cost": pricing},
        "image:image-example": {"id": "image-example", "type": "image", "cost": pricing},
    }}))
    assert model_pricing("https://api.openai.com/v1", "example", "gpt") == (pricing, "pi:openai")
    assert model_pricing("https://api.openai.com/v1", "example-new", "gpt") == (None, None)
    assert model_pricing("https://api.openai.com/v1", "image-example", "gpt") == (None, None)
    assert model_pricing("https://api.openai.com.evil.test/v1", "example", "gpt") == (None, None)
    catalog.write_text("invalid json")
    assert model_pricing("https://api.openai.com/v1", "example", "gpt") == (None, None)


@pytest.mark.parametrize("total", [0, "NaN", -1, None])
def test_unknown_pricing_never_turns_synthetic_usage_cost_into_free_calls(total):
    profile = AgentProfile("implementation", None, None, (), (), _resolved_model())
    event = {"type": "message_end", "message": {"role": "assistant", "usage": {"input": 100, "output": 10, "cost": {"total": total}}}}
    payload = model_usage_event(profile, "TST-1", event)["payload"]
    assert payload["cost_usd"] is None
    assert payload["cost_source"] is None
    assert payload["input_tokens"] == 100


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]", "local.example"])
@pytest.mark.parametrize("slug", ["omlx", "other"])
def test_missing_prices_are_unknown_independent_of_provider_name_and_location(host, slug):
    assert model_pricing(f"http://{host}:11435/v1", "local", slug) == (None, None)


def test_missing_local_pricing_and_invalid_usage_remain_unknown():
    pricing, source = model_pricing("http://127.0.0.1:11435/v1", "local", "omlx")
    model = replace(_resolved_model(), pricing=pricing, pricing_source=source)
    profile = AgentProfile("implementation", None, None, (), (), model)
    event = {"type": "message_end", "message": {"role": "assistant", "usage": {"input": 100, "cost": {"total": 0}}}}
    assert model_usage_event(profile, "TST-1", event)["payload"]["cost_usd"] is None
    event["message"]["usage"]["input"] = "bad count"
    assert model_usage_event(profile, "TST-1", event)["payload"]["cost_usd"] is None


@pytest.mark.parametrize("total,want", [(0, "0"), (0.25, "0.25"), ("0.123", "0.123")])
@pytest.mark.parametrize("with_pricing", [False, True])
def test_explicit_provider_cost_overrides_catalog_and_preserves_reported_zero(total, want, with_pricing):
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5} if with_pricing else None
    model = replace(_resolved_model(), pricing=pricing, pricing_source="pi:openai" if pricing else None)
    profile = AgentProfile("implementation", None, None, (), (), model)
    event = {"type": "message_end", "message": {"role": "assistant", "usage": {
        "input": 1000, "output": 100, "cost": {"total": total, "totalFromProvider": True},
    }}}
    payload = model_usage_event(profile, "session", event)["payload"]
    assert payload["cost_usd"] == want
    assert payload["cost_source"] == "provider"


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_native_cost_requires_explicit_provider_provenance(flag):
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}
    profile = AgentProfile("implementation", None, None, (), (), replace(_resolved_model(), pricing=pricing))
    event = {"type": "message_end", "message": {"role": "assistant", "usage": {
        "input": 1000, "output": 100, "cost": {"total": 0.99, "totalFromProvider": flag},
    }}}
    payload = model_usage_event(profile, "session", event)["payload"]
    assert payload["cost_usd"] == "0.003"
    assert payload["cost_source"] == "catalog"


@pytest.mark.parametrize("total", ["NaN", "Infinity", -1, None, True, [], {}])
def test_invalid_reported_cost_falls_back_to_catalog(total):
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}
    profile = AgentProfile("implementation", None, None, (), (), replace(_resolved_model(), pricing=pricing))
    event = {"type": "message_end", "message": {"role": "assistant", "usage": {
        "input": 1000, "output": 100, "cost": {"total": total, "totalFromProvider": True},
    }}}
    payload = model_usage_event(profile, "session", event)["payload"]
    assert payload["cost_usd"] == "0.003"
    assert payload["cost_source"] == "catalog"


def test_summary_counts_failed_calls_and_unknown_prices_without_duplicates():
    first = {"usage_key": "session:1", "recorded_at": "2026-11-14T22:00:00+00:00",
             "profile": "implementation", "model_provider": "gpt", "model": "example",
             "cost_usd": "0.10", "input_tokens": 100, "output_tokens": 5,
             "cache_read_tokens": 20, "cache_write_tokens": 3, "cache_write_1h_tokens": 2, "stop_reason": "length"}
    second = {**first, "usage_key": "session:2", "profile": "escalation", "cost_usd": "0.20", "stop_reason": "error"}
    third = {**first, "usage_key": "session:3", "cost_usd": None}
    summary = summarize_model_usage([first, first, second, third])
    assert summary["cost_usd"] == "0.30"
    assert (summary["calls"], summary["priced_calls"], summary["unpriced_calls"]) == (3, 2, 1)
    assert summary["input_tokens"] == 300
    assert len(summary["by_model"]) == 2
    assert summary["by_model"][0]["cost_usd"] == "0.10"
    for name, expected in (("input_tokens", 200), ("output_tokens", 10), ("cache_read_tokens", 40),
                           ("cache_write_tokens", 6), ("cache_write_1h_tokens", 4)):
        assert summary["by_model"][0][name] == expected
        assert summary["by_model"][1][name] == expected // 2
    assert summarize_model_usage([])["cost_usd"] is None


def test_summary_retains_mixed_cost_provenance_and_marks_old_prices_legacy():
    first = {"usage_key": "session:1", "recorded_at": "2026-11-15T10:00:00+00:00",
             "profile": "implementation", "model_provider": "shared", "model": "example",
             "cost_usd": "0", "cost_source": "provider"}
    records = [first, {**first, "usage_key": "session:2", "cost_usd": "0.01", "cost_source": "catalog"},
               {**first, "usage_key": "session:3", "cost_usd": "0.02"},
               {**first, "usage_key": "session:4", "cost_usd": None, "cost_source": None}]
    del records[2]["cost_source"]
    before = deepcopy(records)

    summary = summarize_model_usage([*records, first])

    assert summary["cost_usd"] == "0.03"
    assert summary["cost_sources"] == ["catalog", "legacy", "provider"]
    assert summary["by_model"][0]["cost_sources"] == ["catalog", "legacy", "provider"]
    assert records == before
    assert summarize_model_usage([records[3]])["cost_sources"] == []
    assert summarize_model_usage([])["cost_sources"] == []


def test_homebrew_wrapper_discovers_old_untyped_catalog(tmp_path, monkeypatch):
    executable = tmp_path / "Cellar/pi-coding-agent/0.84.2/bin/pi"
    executable.parent.mkdir(parents=True)
    executable.write_text('#!/bin/bash\nexec "$PWD/../libexec/bin/pi" "$@"\n')
    executable.chmod(0o755)
    link = tmp_path / "bin/pi"
    link.parent.mkdir()
    link.symlink_to(executable)
    monkeypatch.setenv("CARLO_PI_EXECUTABLE", str(link))
    catalog = executable.parent.parent / "libexec/lib/node_modules/@earendil-works/pi-coding-agent/node_modules/@earendil-works/pi-ai/dist/providers/data/openai.json"
    catalog.parent.mkdir(parents=True)
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}
    catalog.write_text(json.dumps({"openai-responses": {"old-model": {"id": "old-model", "cost": pricing}}}))
    assert model_pricing("https://api.openai.com/v1", "old-model", "gpt") == (pricing, "pi:openai")


def test_missing_runtime_model_uses_bounded_cached_offline_npm_root(tmp_path, monkeypatch):
    executable = tmp_path / "runtime/bin/pi"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    monkeypatch.setenv("CARLO_PI_EXECUTABLE", str(executable))
    monkeypatch.setenv("CARLO_NPM_EXECUTABLE", "configured-npm")
    runtime_catalog = tmp_path / "runtime/node_modules/@earendil-works/pi-ai/dist/providers/data/openai.json"
    runtime_catalog.parent.mkdir(parents=True)
    runtime_catalog.write_text(json.dumps({"responses": {"old": {"id": "old", "cost": {}}}}))
    root = tmp_path / "other-install/lib/node_modules"
    catalog = root / "@earendil-works/pi-coding-agent/node_modules/@earendil-works/pi-ai/dist/providers/data/openai.json"
    catalog.parent.mkdir(parents=True)
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}
    catalog.write_text(json.dumps({"responses": {"chat:new": {"id": "new", "type": "chat", "cost": pricing}}}))
    calls = []

    def npm_root(command, **kwargs):
        calls.append(command)
        assert 0 < kwargs["timeout"] <= 5
        return SimpleNamespace(returncode=0, stdout=f"{root}\n")

    monkeypatch.setattr(subprocess, "run", npm_root)
    assert model_pricing("https://api.openai.com/v1", "new", "gpt") == (pricing, "pi:openai")
    assert model_pricing("https://api.openai.com/v1", "unknown", "gpt") == (None, None)
    assert calls == [["configured-npm", "root", "-g"]]
    catalog.write_text("invalid")
    assert model_pricing("https://api.openai.com/v1", "new", "gpt") == (None, None)


@pytest.mark.parametrize("failure", [OSError("missing npm"), subprocess.TimeoutExpired("npm", 3)])
def test_catalog_lookup_tolerates_npm_failures(monkeypatch, failure):
    monkeypatch.setenv("CARLO_PI_EXECUTABLE", "carlo-test-missing-pi")

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(subprocess, "run", fail)
    assert model_pricing("https://api.openai.com/v1", "unknown", "gpt") == (None, None)


def test_known_pricing_recomputes_native_zero_and_retains_profile_and_long_cache():
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}
    model = replace(_resolved_model(), pricing=pricing, pricing_source="pi:openai")
    profile = SimpleNamespace(name="implementation", resolved_model=model, profile_id=42)
    event = {"type": "message_end", "message": {"role": "assistant", "usage": {
        "input": 1000, "output": 100, "cacheRead": 1000, "cacheWrite": 1000,
        "cacheWrite1h": 400, "cost": {"total": 0},
    }}}
    payload = model_usage_event(profile, "session", event)["payload"]
    assert payload["cost_usd"] == "0.0062"
    assert payload["cost_source"] == "catalog"
    assert payload["cache_write_1h_tokens"] == 400
    assert payload["profile_id"] == 42


@pytest.mark.parametrize("input_tokens,want", [(900, "0.002865"), (901, "0.005736")])
def test_estimator_uses_strict_highest_total_input_tier(input_tokens, want):
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5, "tiers": [
        {"inputTokensAbove": 1000, "input": 6, "output": 30, "cacheRead": 0.3, "cacheWrite": 7.5},
        {"inputTokensAbove": 500, "input": 3, "output": 15, "cacheRead": 0.15, "cacheWrite": 4},
    ]}
    usage = {"input_tokens": input_tokens, "output_tokens": 10, "cache_read_tokens": 100,
             "cache_write_tokens": 0, "cache_write_1h_tokens": 0}
    # At 1000 input the 500 tier applies; above 1000 the highest threshold wins.
    assert model_usage.estimate_model_cost(pricing, usage) == want


@pytest.mark.parametrize("field,value", [
    ("input_tokens", True), ("output_tokens", -1), ("cache_read_tokens", "2"),
    ("cache_write_1h_tokens", 3), ("input_tokens", None),
])
def test_estimator_rejects_invalid_counters(field, value):
    usage = {"input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 0, "cache_write_tokens": 2}
    usage[field] = value
    assert model_usage.estimate_model_cost({"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}, usage) is None


@pytest.mark.parametrize("rate", ["NaN", "Infinity", -1, None, True])
def test_estimator_rejects_invalid_rates(rate):
    usage = {"input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 0, "cache_write_tokens": 0}
    assert model_usage.estimate_model_cost({"input": rate, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}, usage) is None


@pytest.mark.parametrize("tiers", [None, [None], [{"inputTokensAbove": -1}], [{"inputTokensAbove": 0, "input": 2}]])
def test_estimator_rejects_malformed_context_tiers(tiers):
    usage = {"input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 0, "cache_write_tokens": 0}
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5, "tiers": tiers}
    assert model_usage.estimate_model_cost(pricing, usage) is None


@pytest.mark.parametrize("source,want", [("local", "0"), ("pi:openrouter", None), (None, None)])
def test_recovery_keeps_ambiguous_old_cache_writes_unknown(source, want):
    record = {"cost_usd": None, "pricing": None, "model_provider": "omlx", "model": "example",
              "input_tokens": 1000, "output_tokens": 100, "cache_read_tokens": 0, "cache_write_tokens": 10}
    pricing = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
    recovered = model_usage.recover_model_usage([record], {("omlx", "example"): (pricing, source)})
    assert recovered[0]["cost_usd"] == want
    assert record["cost_usd"] is None


def test_recovery_preserves_unknown_models_and_null_counters():
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}
    record = {"cost_usd": None, "pricing": None, "model_provider": "gpt", "model": "example",
              "input_tokens": 1000, "output_tokens": 100, "cache_read_tokens": 0, "cache_write_tokens": 0}
    assert model_usage.recover_model_usage([record], {}) == [record]
    incomplete = {**record, "output_tokens": None}
    assert model_usage.recover_model_usage([incomplete], {("gpt", "example"): (pricing, "pi:openai")}) == [incomplete]


def test_recovery_is_copied_and_only_prices_complete_unpriced_unambiguous_records():
    pricing = {"input": 2, "output": 10, "cacheRead": 0.1, "cacheWrite": 2.5}
    original = {"usage_key": "session:1", "recorded_at": "2026-11-14T22:00:00+00:00",
                "profile": "implementation", "model_provider": "gpt", "model": "example",
                "cost_usd": None, "pricing": None, "input_tokens": 1000, "output_tokens": 100,
                "cache_read_tokens": 0, "cache_write_tokens": 0}
    records = [original, {**original, "usage_key": "session:2", "cache_read_tokens": None},
               {**original, "usage_key": "session:3", "cost_usd": "0"},
               {**original, "usage_key": "session:4", "pricing": pricing},
               {**original, "usage_key": "session:5", "model_provider": "other", "cache_write_tokens": 10},
               {**original, "usage_key": "session:6", "model_provider": "other", "cache_write_tokens": 10, "cache_write_1h_tokens": 5},
               {**original, "usage_key": "session:7", "cache_write_tokens": 10}]
    del records[1]["cache_read_tokens"]
    before = deepcopy(records)
    recovered = model_usage.recover_model_usage(records, {
        ("gpt", "example"): (pricing, "pi:openai"), ("other", "example"): (pricing, "pi:openrouter"),
    })
    assert records == before
    assert recovered[0]["cost_usd"] == "0.003"
    assert recovered[0]["cost_recovered"] is True
    assert recovered[0]["pricing"] == pricing
    assert recovered[0]["pricing_source"] == "pi:openai"
    assert recovered[0]["cost_source"] == "catalog"
    assert all("cost_recovered" not in recovered[index] for index in (1, 2, 3, 4))
    assert recovered[5]["cost_usd"] == "0.0030325"
    assert recovered[6]["cost_usd"] == "0.003025"
    assert all(copy is not source for copy, source in zip(recovered, records))
    summary = summarize_model_usage([*recovered, recovered[0]])
    assert (summary["calls"], summary["priced_calls"], summary["recovered_calls"], summary["unpriced_calls"]) == (7, 4, 3, 3)
    assert summary["by_model"][0]["recovered_calls"] == 2
    assert summary["cache_write_1h_tokens"] == 5
def test_subscription_usage_never_acquires_an_api_price_from_the_catalog():
    model = replace(_resolved_model(), billing_mode="subscription", pricing={"input": 100, "output": 200})
    profile = SimpleNamespace(name="advisor", resolved_model=model, profile_id=1)
    payload = model_usage_event(profile, "sub-session", {
        "type": "message_end", "message": {"role": "assistant", "usage": {
            "input": 1000, "output": 50, "cost": {"total": 999, "totalFromProvider": True},
        }},
    })["payload"]
    assert payload["cost_source"] == "subscription"
    assert payload["cost_usd"] is payload["pricing"] is None
    recovered = recover_model_usage([payload], {(payload["model_provider"], payload["model"]): ({"input": 100, "output": 200}, "pi:openai")})
    assert recovered[0]["cost_usd"] is None
    summary = summarize_model_usage(recovered)
    assert summary["subscription_calls"] == 1
    assert summary["unpriced_calls"] == summary["priced_calls"] == 0
    assert summary["by_model"][0]["subscription_calls"] == 1
    assert summary["output_tokens"] == 50
