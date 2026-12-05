from decimal import Decimal, InvalidOperation
import re
from typing import Any


def normalize_execution_policy(policy: object) -> dict[str, Any]:
    if not isinstance(policy, dict):
        raise ValueError("execution_policy must be an object")
    limits = {"max_attempts": 1, "max_escalations": 0, "max_tool_calls": 1}
    unknown = set(policy) - {*limits, "max_cost_usd"}
    if unknown:
        raise ValueError(f"unknown execution_policy fields: {', '.join(sorted(map(str, unknown)))}")
    normalized = dict(policy)
    for key, minimum in limits.items():
        if key in policy and (type(policy[key]) is not int or policy[key] < minimum):
            raise ValueError(f"{key} must be an integer >= {minimum}")
    if "max_cost_usd" in policy:
        value = policy["max_cost_usd"]
        if not isinstance(value, str) or len(value) > 64 or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", value):
            raise ValueError("max_cost_usd must be a finite positive decimal string")
        try:
            amount = Decimal(value)
        except InvalidOperation:
            amount = Decimal("NaN")
        if not amount.is_finite() or amount <= 0:
            raise ValueError("max_cost_usd must be a finite positive decimal string")
        decimal_string = format(amount, "f")
        normalized["max_cost_usd"] = decimal_string.rstrip("0").rstrip(".") if "." in decimal_string else decimal_string
    return normalized
