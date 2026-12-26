"""Standalone provider balance adapter.

Classifies a provider from ``kind``/``base_url`` only, performs a single live
OpenRouter credits request when supported, and returns a normalized result.
No database, routing, catalog, logging or credential-decryption dependencies:
the caller decrypts the credential before calling ``read_provider_balance``.
"""

from __future__ import annotations

import asyncio
import http.client
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Mapping, Protocol
from urllib.parse import urlsplit

SUBSCRIPTION_KIND = "pi-subscription"
OPENROUTER_KIND = "openai-compatible"
OPENROUTER_HOST = "openrouter.ai"
OPENROUTER_CREDITS_URL = "https://openrouter.ai/api/v1/credits"
OPENROUTER_BASE_PATH = "/api/v1"
MAX_BODY_BYTES = 64 * 1024  # 64 KiB
MAX_AMOUNT_DIGITS = 30
# Magnitude bounds checked before subtraction and formatting, so a huge
# exponent can never allocate an unbounded output string.
MAX_INTEGER_DIGITS = 40
MAX_FRACTION_DIGITS = 20

BalanceStatus = Literal["available", "subscription", "unsupported", "error"]

ERROR_CODES = frozenset(
    {
        "credential_missing",
        "timeout",
        "network_error",
        "redirect_blocked",
        "http_error",
        "response_too_large",
        "invalid_response",
        "credential_unavailable",
    }
)


@dataclass(frozen=True)
class BalanceHttpResponse:
    status: int
    body: bytes


class BalanceTransport(Protocol):
    async def get(
        self, url: str, headers: Mapping[str, str], *, timeout: float, max_bytes: int
    ) -> BalanceHttpResponse: ...


@dataclass(frozen=True)
class BalanceResult:
    status: BalanceStatus
    currency: str | None
    total_credits: str | None
    total_usage: str | None
    remaining: str | None
    checked_at: str
    error_code: str | None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(now: datetime | None) -> str:
    moment = now if now is not None else _utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _is_openrouter(kind: str, base_url: str) -> bool:
    if kind != OPENROUTER_KIND:
        return False
    try:
        parts = urlsplit(base_url)
        # Accessing .port raises ValueError for a non-numeric port, e.g.
        # "https://openrouter.ai:bad/api/v1"; malformed URLs are unsupported.
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https":
        return False
    if (parts.hostname or "").lower() != OPENROUTER_HOST:
        return False
    if parts.username is not None or parts.password is not None:
        return False
    if port not in (None, 443):
        return False
    if parts.query or parts.fragment:
        return False
    # Normalize trailing slash so "/api/v1/" and "/api/v1" both match.
    return parts.path.rstrip("/") == OPENROUTER_BASE_PATH


def is_openrouter_provider(kind: str, base_url: str) -> bool:
    """Public classification used by callers to decide whether to decrypt."""
    return _is_openrouter(kind, base_url)


def error_result(error_code: str, *, now: datetime | None = None) -> BalanceResult:
    """Sanitized error result for caller-detected failures (e.g. decryption)."""
    if error_code not in ERROR_CODES:
        raise ValueError(f"unknown error code: {error_code}")
    return _result("error", error_code, now)


def _result(
    status: BalanceStatus,
    error_code: str | None,
    now: datetime | None,
    amounts: tuple[Decimal, Decimal, Decimal] | None = None,
) -> BalanceResult:
    total_credits = total_usage = remaining = currency = None
    if amounts is not None:
        total, usage, left = amounts
        total_credits = _decimal_str(total)
        total_usage = _decimal_str(usage)
        remaining = _decimal_str(left)
        currency = "USD"
    return BalanceResult(
        status=status,
        currency=currency,
        total_credits=total_credits,
        total_usage=total_usage,
        remaining=remaining,
        checked_at=_timestamp(now),
        error_code=error_code,
    )


def _decimal_str(value: Decimal) -> str:
    # Plain decimal string, never scientific notation.
    if value == 0:
        value = abs(value)
    return format(value, "f")


def _parse_amount(value: object) -> Decimal | None:
    if not isinstance(value, Decimal):
        return None
    if not value.is_finite():
        return None
    _, digits, exponent = value.as_tuple()
    if len(digits) > MAX_AMOUNT_DIGITS:
        return None
    integer_digits = len(digits) + max(exponent, 0)
    fraction_digits = max(-exponent, 0)
    if integer_digits > MAX_INTEGER_DIGITS or fraction_digits > MAX_FRACTION_DIGITS:
        return None
    return value


def _tuple_to_int(digits: tuple[int, ...]) -> int:
    return int("".join(str(d) for d in digits))


def _int_to_decimal(value: int, scale: int) -> Decimal:
    if value == 0:
        return Decimal(0)
    sign = 1 if value < 0 else 0
    digits = tuple(int(char) for char in str(abs(value)))
    return Decimal((sign, digits, scale))


def _exact_subtract(a: Decimal, b: Decimal) -> Decimal:
    # Rescale both operands to a common scale with plain integer arithmetic:
    # exact for any exponent gap, with no context precision or rounding.
    _, digits_a, exp_a = a.as_tuple()
    _, digits_b, exp_b = b.as_tuple()
    scale = min(exp_a, exp_b)
    ia = _tuple_to_int(digits_a) * 10 ** (exp_a - scale)
    ib = _tuple_to_int(digits_b) * 10 ** (exp_b - scale)
    return _int_to_decimal(ia - ib, scale)


class DefaultBalanceTransport:
    """Single HTTPS GET via http.client in a worker thread; never redirects."""

    async def get(
        self, url: str, headers: Mapping[str, str], *, timeout: float, max_bytes: int
    ) -> BalanceHttpResponse:
        return await asyncio.to_thread(self._get, url, headers, timeout, max_bytes)

    @staticmethod
    def _get(url: str, headers: Mapping[str, str], timeout: float, max_bytes: int) -> BalanceHttpResponse:
        parts = urlsplit(url)
        if parts.scheme != "https":
            raise ValueError("https required")
        conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=timeout)
        try:
            target = parts.path or "/"
            if parts.query:
                target += "?" + parts.query
            conn.request("GET", target, headers=dict(headers))
            response = conn.getresponse()
            body = response.read(max_bytes + 1)
            return BalanceHttpResponse(status=response.status, body=body)
        finally:
            conn.close()


def _parse_payload(body: bytes) -> tuple[Decimal, Decimal]:
    text = body.decode("utf-8")
    payload = json.loads(text, parse_int=Decimal, parse_float=Decimal, parse_constant=_reject_constant)
    if not isinstance(payload, dict):
        raise ValueError("root must be an object")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("data must be an object")
    total = _parse_amount(data.get("total_credits"))
    usage = _parse_amount(data.get("total_usage"))
    if total is None or usage is None:
        raise ValueError("invalid numeric fields")
    return total, usage


def _reject_constant(name: str) -> Decimal:
    # NaN / Infinity are not valid credit amounts.
    raise ValueError(f"non-finite constant: {name}")


async def read_provider_balance(
    kind: str,
    base_url: str,
    credential: str | None,
    *,
    transport: BalanceTransport | None = None,
    now: datetime | None = None,
    timeout_seconds: float = 10.0,
) -> BalanceResult:
    if kind == SUBSCRIPTION_KIND:
        return _result("subscription", None, now)
    if not is_openrouter_provider(kind, base_url):
        return _result("unsupported", None, now)
    if not credential:
        return _result("error", "credential_missing", now)

    effective = transport if transport is not None else DefaultBalanceTransport()
    headers = {"Authorization": f"Bearer {credential}", "Accept": "application/json"}
    try:
        response = await effective.get(
            OPENROUTER_CREDITS_URL, headers, timeout=timeout_seconds, max_bytes=MAX_BODY_BYTES
        )
    except TimeoutError:
        return _result("error", "timeout", now)
    except OSError:
        return _result("error", "network_error", now)
    except Exception:
        # Never expose transport exception text.
        return _result("error", "network_error", now)

    if 300 <= response.status < 400:
        return _result("error", "redirect_blocked", now)
    if response.status != 200:
        return _result("error", "http_error", now)
    if len(response.body) > MAX_BODY_BYTES:
        return _result("error", "response_too_large", now)

    try:
        total, usage = _parse_payload(response.body)
    except Exception:
        return _result("error", "invalid_response", now)

    remaining = _exact_subtract(total, usage)
    return _result("available", None, now, amounts=(total, usage, remaining))
