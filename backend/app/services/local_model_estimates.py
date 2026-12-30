"""Optional reference prices for an exact provider channel and model. Never an admission check."""

import json
import re
from os import getenv


def estimate(*, provider: dict, model: str, prompt_tokens: int | None,
             completion_tokens: int | None) -> tuple[str | None, int | None]:
    if prompt_tokens is None or completion_tokens is None:
        return None, None
    raw = getenv("EDUMIND_LOCAL_MODEL_PRICES", "")
    if not raw or len(raw) > 65536:
        return None, None
    try:
        matches = [row for row in json.loads(raw) if all(row.get(field) == provider[field]
                   for field in ("provider_type", "base_url", "protocol")) and row.get("model_id") == model]
        if len(matches) != 1:
            return None, None
        row = matches[0]
        currency = row["currency"]
        rates = row["input_micros_per_million"], row["output_micros_per_million"]
        if not re.fullmatch(r"[A-Z]{3}", currency) or any(
            type(rate) is not int or not 0 <= rate <= 10**12 for rate in rates
        ):
            return None, None
        cost = (prompt_tokens * rates[0] + completion_tokens * rates[1] + 500_000) // 1_000_000
        return (currency, cost) if cost <= 2**53 - 1 else (None, None)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None, None
