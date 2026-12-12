"""Per-response API costs, distinguishing provider charges from catalog estimates."""

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4


@lru_cache(maxsize=8)
def _npm_global_root(executable: str) -> Path | None:
    try:
        result = subprocess.run([executable, "root", "-g"], capture_output=True, text=True, timeout=3, check=False)
        root = Path(result.stdout.strip())
        return root if result.returncode == 0 and root.is_absolute() else None
    except (OSError, subprocess.SubprocessError):
        return None


def _catalogs(executable: str | None, provider: str):
    relative = Path(f"@earendil-works/pi-ai/dist/providers/data/{provider}.json")
    if executable:
        for parent in Path(executable).resolve().parents:
            yield parent / "node_modules" / relative
            yield parent / "libexec/lib/node_modules/@earendil-works/pi-coding-agent/node_modules" / relative
    root = _npm_global_root(os.getenv("CARLO_NPM_EXECUTABLE", "npm"))
    if root:
        yield root / "@earendil-works/pi-coding-agent/node_modules" / relative


def model_pricing(base_url: str, model_id: str, provider_slug: str) -> tuple[dict | None, str | None]:
    host = urlparse(base_url).hostname
    provider = {"api.openai.com": "openai", "openrouter.ai": "openrouter"}.get(host)
    executable = shutil.which(os.getenv("CARLO_PI_EXECUTABLE", "pi"))
    if provider is None:
        return None, None
    for catalog in _catalogs(executable, provider):
        try:
            data = json.loads(catalog.read_text())
            for models in data.values():
                for model in models.values():
                    if model.get("id") == model_id and model.get("type", "chat") == "chat":
                        cost = model.get("cost")
                        if isinstance(cost, dict) and all(key in cost for key in ("input", "output", "cacheRead", "cacheWrite")):
                            return cost, f"pi:{provider}"
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return None, None


def _amount(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() and amount >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def estimate_model_cost(pricing: dict | None, usage: dict) -> str | None:
    """Estimate one response from ledger counters using Pi's per-million rates."""
    if not isinstance(pricing, dict):
        return None
    names = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    counts = [usage.get(name) for name in names]
    long_write = usage.get("cache_write_1h_tokens", 0)
    if any(type(value) is not int or value < 0 for value in [*counts, long_write]):
        return None
    input_tokens, output_tokens, cache_read, cache_write = counts
    if long_write > cache_write:
        return None
    rates = pricing
    threshold = Decimal(-1)
    tiers = pricing.get("tiers", [])
    if not isinstance(tiers, list):
        return None
    for tier in tiers:
        if not isinstance(tier, dict):
            return None
        above = _amount(tier.get("inputTokensAbove"))
        if above is None:
            return None
        if input_tokens + cache_read + cache_write > above > threshold:
            rates, threshold = tier, above
    values = [_amount(rates.get(name)) for name in ("input", "output", "cacheRead", "cacheWrite")]
    if any(value is None for value in values):
        return None
    input_rate, output_rate, read_rate, write_rate = values
    total = (input_tokens * input_rate + output_tokens * output_rate + cache_read * read_rate
             + (cache_write - long_write) * write_rate + long_write * input_rate * 2) / 1_000_000
    return str(total)


def model_usage_event(profile, session_id: str, event: dict) -> dict | None:
    if event.get("type") != "message_end":
        return None
    message = event.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    usage = message.get("usage")
    if not isinstance(usage, dict):
        return None
    model = profile.resolved_model
    pricing = model.pricing if model else None
    response_id = message.get("responseId")
    call_id = response_id or message.get("timestamp") or uuid4().hex
    tokens = {}
    valid_tokens = True
    for target, source in (("input_tokens", "input"), ("output_tokens", "output"), ("cache_read_tokens", "cacheRead"), ("cache_write_tokens", "cacheWrite"), ("cache_write_1h_tokens", "cacheWrite1h")):
        value = usage.get(source, 0)
        if value is None:
            value = 0
        if type(value) is not int or value < 0:
            value, valid_tokens = 0, False
        tokens[target] = value
    cost = usage.get("cost")
    reported = _amount(cost.get("total")) if isinstance(cost, dict) and cost.get("totalFromProvider") is True else None
    amount = str(reported) if reported is not None else estimate_model_cost(pricing, tokens) if valid_tokens else None
    cost_source = "provider" if reported is not None else "catalog" if amount is not None else None
    if model and model.billing_mode == "subscription":
        pricing, amount, cost_source = None, None, "subscription"
    output_evidence = {}
    if message.get("stopReason") == "length":
        parts = message.get("content") or []
        output_evidence = {
            "max_output_tokens": model.max_tokens if model else None,
            "reasoning_only": bool(parts) and all(
                isinstance(part, dict) and part.get("type") == "thinking" for part in parts
            ),
        }
    return {"type": "model.usage", "payload": {
        "usage_key": f"{session_id}:{call_id}", "session_id": session_id,
        "response_id": response_id, "profile": profile.name,
        "profile_id": getattr(profile, "profile_id", None),
        "model_provider": model.provider_slug if model else None,
        "model": model.external_id if model else message.get("model"),
        **tokens,
        "cost_usd": amount,
        "cost_source": cost_source,
        "pricing": pricing, "pricing_source": model.pricing_source if model else None,
        "stop_reason": message.get("stopReason"),
        **output_evidence,
        "recorded_at": datetime.now(UTC).isoformat(),
    }}


def recover_model_usage(records: list[dict], rate_tables: dict[tuple[str, str], tuple[dict | None, str | None]]) -> list[dict]:
    """Project missing captured costs without changing the original event ledger."""
    recovered = []
    for record in records:
        copy = dict(record)
        recovered.append(copy)
        if record.get("cost_source") == "subscription" or record.get("cost_usd") is not None or record.get("pricing") is not None:
            continue
        pricing, source = rate_tables.get((record.get("model_provider"), record.get("model")), (None, None))
        if record.get("cache_write_tokens", 0) and "cache_write_1h_tokens" not in record and source not in {"pi:openai", "local"}:
            continue
        amount = estimate_model_cost(pricing, record)
        if amount is not None:
            copy.update(cost_usd=amount, cost_source="catalog", pricing=pricing, pricing_source=source, cost_recovered=True)
    return recovered


async def record_model_usage(session, task_id: str, payload: dict, discovery_id: int | None = None) -> None:
    from sqlalchemy import select
    from .models import Event, Task

    parent = (await session.execute(select(Task.parent_task_id).where(Task.id == task_id))).first()
    if parent is None:
        return
    exists = await session.scalar(select(Event.sequence).where(
        Event.task_id == task_id, Event.type == "model.usage",
        Event.payload["usage_key"].astext == payload["usage_key"],
    ).limit(1))
    if exists is not None:
        return
    session.add(Event(task_id=task_id, discovery_id=discovery_id, type="model.usage", payload={
        **payload, "parent_task_id": parent[0],
    }))
    await session.commit()


async def record_discovery_usage(session, discovery_id: int, payload: dict, proposal_id: str | None = None) -> None:
    from sqlalchemy import select
    from .models import Discovery, Event

    owner = (await session.execute(select(Discovery.task_id).where(Discovery.id == discovery_id))).first()
    if owner is None:
        return
    if owner[0] is not None:
        await record_model_usage(session, owner[0], payload, discovery_id)
        return
    exists = await session.scalar(select(Event.sequence).where(
        Event.discovery_id == discovery_id, Event.type == "model.usage",
        Event.payload["usage_key"].astext == payload["usage_key"],
    ).limit(1))
    if exists is not None:
        return
    session.add(Event(discovery_id=discovery_id, type="model.usage", payload={
        **payload, "proposal_id": proposal_id,
    }))
    await session.commit()


def summarize_model_usage(records: list[dict]) -> dict:
    total = Decimal(0)
    seen = set()
    groups = {}
    cost_sources = set()
    calls = priced = recovered = subscription = 0
    tokens = {key: 0 for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cache_write_1h_tokens")}
    started_at = None
    for record in records:
        key = record["usage_key"]
        if key in seen:
            continue
        seen.add(key)
        calls += 1
        for name in tokens:
            tokens[name] += record.get(name, 0)
        stamp = record["recorded_at"]
        started_at = min(started_at, stamp) if started_at else stamp
        identity = (record.get("model_provider"), record.get("model"), record["profile"])
        group = groups.setdefault(identity, {"model_provider": identity[0], "model": identity[1], "profile": identity[2], "calls": 0, "priced_calls": 0, "subscription_calls": 0, "recovered_calls": 0, "amount": Decimal(0), "cost_sources": set(), **dict.fromkeys(tokens, 0)})
        group["calls"] += 1
        for name in tokens:
            group[name] += record.get(name, 0)
        amount = _amount(record.get("cost_usd"))
        if record.get("cost_source") == "subscription":
            subscription += 1
            group["subscription_calls"] += 1
            cost_sources.add("subscription")
            group["cost_sources"].add("subscription")
            continue
        if amount is not None:
            source = record.get("cost_source") or "legacy"
            cost_sources.add(source)
            group["cost_sources"].add(source)
            total += amount
            priced += 1
            group["amount"] += amount
            group["priced_calls"] += 1
            if record.get("cost_recovered") is True:
                recovered += 1
                group["recovered_calls"] += 1
    breakdown = []
    for group in groups.values():
        amount = group.pop("amount")
        sources = group.pop("cost_sources")
        breakdown.append({**group, "cost_sources": sorted(sources), "cost_usd": str(amount) if group["priced_calls"] else None})
    return {"calls": calls, "priced_calls": priced, "subscription_calls": subscription, "unpriced_calls": calls - priced - subscription, "recovered_calls": recovered,
            "cost_usd": str(total) if priced else None, "cost_sources": sorted(cost_sources), "currency": "USD",
            "started_at": started_at, **tokens, "by_model": breakdown}
