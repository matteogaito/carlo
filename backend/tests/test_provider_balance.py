from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from carlo.provider_balance import (
    BalanceHttpResponse,
    BalanceTransport,
    DefaultBalanceTransport,
    error_result,
    is_openrouter_provider,
    read_provider_balance,
)

OPENROUTER_URL = "https://openrouter.ai/api/v1"
FIXED_NOW = datetime(2026, 2, 18, 12, 30, 45, tzinfo=timezone.utc)


class RecordingTransport:
    """Fakes a BalanceTransport and records the request it receives."""

    def __init__(self, response: BalanceHttpResponse | Exception):
        self.response = response
        self.calls: list[dict] = []

    async def get(self, url, headers, *, timeout, max_bytes) -> BalanceHttpResponse:
        self.calls.append({"url": url, "headers": headers, "timeout": timeout, "max_bytes": max_bytes})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def raw_credits_body(total_credits: str, total_usage: str) -> bytes:
    return f'{{"data": {{"total_credits": {total_credits}, "total_usage": {total_usage}}}}}'.encode()


def ok(body: bytes = None, status: int = 200) -> BalanceHttpResponse:
    if body is None:
        body = raw_credits_body("20", "7.25")
    return BalanceHttpResponse(status=status, body=body)


# --- classification -------------------------------------------------------


def test_is_openrouter_provider_public_classification():
    assert is_openrouter_provider("openai-compatible", OPENROUTER_URL) is True
    assert is_openrouter_provider("openai-compatible", OPENROUTER_URL + "/") is True
    assert is_openrouter_provider("openai-compatible", "https://openrouter.ai/api/v1/extra") is False
    assert is_openrouter_provider("openai-compatible", "https://openrouter.ai.evil.test/api/v1") is False
    assert is_openrouter_provider("openai-compatible", "https://evil.test/openrouter.ai") is False
    assert is_openrouter_provider("openai-compatible", "https://user:pass@openrouter.ai/api/v1") is False
    assert is_openrouter_provider("openai-compatible", "http://openrouter.ai/api/v1") is False
    assert is_openrouter_provider("openai-compatible", "https://openrouter.ai:bad/api/v1") is False
    assert is_openrouter_provider("anthropic", OPENROUTER_URL) is False
    assert is_openrouter_provider("pi-subscription", OPENROUTER_URL) is False


def test_error_result_is_sanitized_and_uses_utc_timestamp():
    result = error_result("credential_unavailable", now=FIXED_NOW)
    assert result.status == "error"
    assert result.error_code == "credential_unavailable"
    assert result.currency is None
    assert result.total_credits is None
    assert result.total_usage is None
    assert result.remaining is None
    assert result.checked_at == "2026-02-18T12:30:45Z"
    parsed = datetime.fromisoformat(error_result("timeout").checked_at.replace("Z", "+00:00"))
    assert parsed.tzinfo == timezone.utc
    with pytest.raises(ValueError):
        error_result("not_a_safe_code")


async def test_openrouter_supported_by_kind_and_url_only():
    transport = RecordingTransport(ok())
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport, now=FIXED_NOW
    )
    assert result.status == "available"
    assert result.currency == "USD"
    assert result.total_credits == "20"
    assert result.total_usage == "7.25"
    assert result.remaining == "12.75"
    assert result.checked_at == "2026-02-18T12:30:45Z"
    assert result.error_code is None
    assert len(transport.calls) == 1


async def test_trailing_slash_base_url_accepted():
    transport = RecordingTransport(ok())
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL + "/", "sk-key", transport=transport
    )
    assert result.status == "available"


@pytest.mark.parametrize(
    "base_url",
    [
        "https://openrouter.ai.evil.test/api/v1",
        "https://evil.test/openrouter.ai",
        "https://user:pass@openrouter.ai/api/v1",
        "http://openrouter.ai/api/v1",
        "https://openrouter.ai/v1",
        "https://openrouter.ai/api/v1/extra",
        "https://openrouter.ai/api/v1?x=1",
        "https://openrouter.ai/api/v1#frag",
        "https://openrouter.ai:8443/api/v1",
        "https://openrouter.ai:bad/api/v1",
        "not a url",
    ],
)
async def test_malicious_or_incompatible_urls_are_unsupported(base_url):
    transport = RecordingTransport(ok())
    result = await read_provider_balance(
        "openai-compatible", base_url, "sk-key", transport=transport, now=FIXED_NOW
    )
    assert result.status == "unsupported"
    assert result.error_code is None
    assert transport.calls == []


async def test_openrouter_kind_only_via_kind_field():
    # A non openai-compatible kind pointing at the real URL stays unsupported.
    transport = RecordingTransport(ok())
    result = await read_provider_balance("anthropic", OPENROUTER_URL, "sk-key", transport=transport)
    assert result.status == "unsupported"
    assert transport.calls == []


async def test_subscription_never_calls_transport():
    transport = RecordingTransport(ok())
    result = await read_provider_balance("pi-subscription", "https://example.test", None, transport=transport)
    assert result.status == "subscription"
    assert result.currency is None
    assert result.total_credits is None
    assert result.error_code is None
    assert transport.calls == []


async def test_unknown_provider_never_calls_transport():
    transport = RecordingTransport(ok())
    result = await read_provider_balance("ollama", "http://localhost:11434", None, transport=transport)
    assert result.status == "unsupported"
    assert transport.calls == []


# --- request shape --------------------------------------------------------


async def test_request_is_single_get_to_fixed_url_with_bearer():
    transport = RecordingTransport(ok())
    await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-secret", transport=transport,
        now=FIXED_NOW, timeout_seconds=3.5,
    )
    assert len(transport.calls) == 1
    call = transport.calls[0]
    assert call["url"] == "https://openrouter.ai/api/v1/credits"
    assert call["headers"]["Authorization"] == "Bearer sk-secret"
    assert call["timeout"] == 3.5
    assert call["max_bytes"] == 64 * 1024


@pytest.mark.parametrize("credential", [None, ""])
async def test_missing_credential_does_not_call_transport(credential):
    transport = RecordingTransport(ok())
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, credential, transport=transport, now=FIXED_NOW
    )
    assert result.status == "error"
    assert result.error_code == "credential_missing"
    assert result.currency is None
    assert transport.calls == []


# --- decimal arithmetic ---------------------------------------------------


async def test_decimal_subtraction_has_no_float_rounding():
    transport = RecordingTransport(ok(raw_credits_body("0.1", "0.02")))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.remaining == "0.08"


async def test_subtraction_exact_with_very_different_exponents():
    # 1e20 - 0.01 must stay exact, not collapse to 1.00E+20.
    transport = RecordingTransport(ok(raw_credits_body("1e20", "0.01")))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.status == "available"
    assert result.remaining == "99999999999999999999.99"


async def test_subtraction_exact_for_thirty_digit_result():
    # 1e30 - 1 must yield exactly thirty nines.
    transport = RecordingTransport(ok(raw_credits_body("1e30", "1")))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.status == "available"
    assert result.remaining == "9" * 30


async def test_huge_exponent_is_rejected_without_giant_output():
    # Beyond the magnitude bound: invalid_response, no unbounded string.
    transport = RecordingTransport(ok(raw_credits_body("1e1000", "1")))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.status == "error"
    assert result.error_code == "invalid_response"
    assert result.total_credits is None
    assert result.remaining is None


async def test_tiny_exponent_is_rejected_without_giant_output():
    transport = RecordingTransport(ok(raw_credits_body("1e-100", "1")))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.status == "error"
    assert result.error_code == "invalid_response"
    assert result.total_credits is None


async def test_credit_amounts_stay_exact_strings():
    body = json.dumps({"data": {"total_credits": "100", "total_usage": "0.005"}})
    transport = RecordingTransport(BalanceHttpResponse(200, body.encode()))
    # JSON strings are rejected, not coerced.
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.status == "error"
    assert result.error_code == "invalid_response"


# --- invalid payloads -----------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        b"{not json",
        b"[]",
        b'"text"',
        b"{}",
        b'{"data": 5}',
        b'{"data": {}}',
        b'{"data": {"total_credits": 20}}',
        b'{"data": {"total_usage": 1}}',
        b'{"data": {"total_credits": "20", "total_usage": 1}}',
        b'{"data": {"total_credits": true, "total_usage": 1}}',
        b'{"data": {"total_credits": NaN, "total_usage": 1}}',
        b'{"data": {"total_credits": Infinity, "total_usage": 1}}',
        b'{"data": {"total_credits": 1' + b"9" * 40 + b', "total_usage": 1}}',
        b"",
    ],
)
async def test_invalid_payloads_map_to_invalid_response(body):
    transport = RecordingTransport(BalanceHttpResponse(200, body))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport, now=FIXED_NOW
    )
    assert result.status == "error"
    assert result.error_code == "invalid_response"
    assert result.currency is None
    assert result.remaining is None


# --- transport errors -----------------------------------------------------


async def test_body_over_limit_is_rejected():
    body = b'{"data": {"total_credits": 20, "total_usage": 7.25}}' + b"x" * (64 * 1024)
    transport = RecordingTransport(BalanceHttpResponse(200, body))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.status == "error"
    assert result.error_code == "response_too_large"


async def test_timeout_is_sanitized():
    transport = RecordingTransport(TimeoutError("connect to openrouter.ai failed"))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport, now=FIXED_NOW
    )
    assert result.status == "error"
    assert result.error_code == "timeout"
    assert "openrouter" not in (result.error_code or "")


async def test_oserror_is_sanitized():
    transport = RecordingTransport(OSError("ssl: certificate verify failed for sk-secret"))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.error_code == "network_error"


async def test_unexpected_transport_exception_is_sanitized():
    transport = RecordingTransport(RuntimeError("boom sk-secret"))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.error_code == "network_error"


@pytest.mark.parametrize("status", [301, 302, 307])
async def test_redirects_are_blocked(status):
    transport = RecordingTransport(BalanceHttpResponse(status, b""))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport
    )
    assert result.status == "error"
    assert result.error_code == "redirect_blocked"


@pytest.mark.parametrize("status", [401, 403, 500])
async def test_http_errors_are_sanitized(status):
    transport = RecordingTransport(BalanceHttpResponse(status, b'{"error": "sk-secret leaked"}'))
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport, now=FIXED_NOW
    )
    assert result.status == "error"
    assert result.error_code == "http_error"
    assert "sk-secret" not in repr(result)


async def test_checked_at_uses_injected_now():
    transport = RecordingTransport(ok())
    result = await read_provider_balance(
        "openai-compatible", OPENROUTER_URL, "sk-key", transport=transport, now=FIXED_NOW
    )
    assert result.checked_at == "2026-02-18T12:30:45Z"


async def test_checked_at_defaults_to_utc():
    transport = RecordingTransport(ok())
    result = await read_provider_balance("openai-compatible", OPENROUTER_URL, "sk-key", transport=transport)
    parsed = datetime.fromisoformat(result.checked_at.replace("Z", "+00:00"))
    assert parsed.tzinfo == timezone.utc


# --- default transport safety ---------------------------------------------


def test_default_transport_uses_https_connection_and_refuses_non_https():
    # Unit-level: the helper only talks https; http scheme must raise.
    with pytest.raises(ValueError):
        DefaultBalanceTransport._get("http://openrouter.ai/api/v1/credits", {}, 1.0, 1024)
