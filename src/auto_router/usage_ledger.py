"""Pure aggregation of usage-ledger rows into deterministic summaries.

The durable ledger (:mod:`auto_router.ledger`) stores one row per routed
request. This module turns those rows (plain mappings or SQLite rows) into
stable totals, per-provider and per-provider/model breakdowns without any I/O.

It is deliberately inert: it opens no database, reads no settings, calls no
provider, consults no clock, makes no routing/privacy/quota decision and never
mutates the rows it is given. Output ordering is independent of input order.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from typing import Any

UNKNOWN = "unknown"

_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


def _field(row: Any, key: str) -> Any:
    """Read a field from a mapping-like row without raising on odd inputs."""
    getter = getattr(row, "get", None)
    if callable(getter):
        return getter(key)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return None


def _coerce_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _coerce_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _parse_quota_units(value: Any) -> Mapping[str, Any]:
    """Accept a mapping or the JSON text stored by the durable ledger."""
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, Mapping) else {}
    return {}


def _is_success(row: Any) -> bool:
    """Mirror the ledger's success rule: error fields or 4xx/5xx are failures.

    A missing or unparseable status code is not a failure by itself (the ledger
    records rows before a provider responds).
    """
    if _field(row, "error_type") or _field(row, "error_message"):
        return False
    status = _coerce_int(_field(row, "status_code"))
    return status is None or 200 <= status < 400


def _new_bucket() -> dict[str, Any]:
    return {
        "requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "successes": 0,
        "failures": 0,
        "_latency_total": 0.0,
        "_latency_count": 0,
        "_quota_units": {},
    }


def _accumulate(bucket: dict[str, Any], row: Any) -> None:
    bucket["requests"] += 1
    for field in _FIELDS:
        bucket[field] += _coerce_int(_field(row, field)) or 0
    if _is_success(row):
        bucket["successes"] += 1
    else:
        bucket["failures"] += 1
    latency = _coerce_number(_field(row, "latency_ms"))
    if latency is not None:
        bucket["_latency_total"] += latency
        bucket["_latency_count"] += 1
    quotas: dict[str, float] = bucket["_quota_units"]
    for name, raw in _parse_quota_units(_field(row, "quota_units")).items():
        amount = _coerce_number(raw)
        if amount is not None:
            quotas[str(name)] = quotas.get(str(name), 0.0) + amount


def _finalize(bucket: dict[str, Any]) -> dict[str, Any]:
    count = bucket["_latency_count"]
    quotas = bucket["_quota_units"]
    return {
        "requests": bucket["requests"],
        "input_tokens": bucket["input_tokens"],
        "output_tokens": bucket["output_tokens"],
        "total_tokens": bucket["total_tokens"],
        "successes": bucket["successes"],
        "failures": bucket["failures"],
        "avg_latency_ms": int(round(bucket["_latency_total"] / count)) if count else 0,
        "quota_units": {key: round(quotas[key], 3) for key in sorted(quotas)},
    }


def aggregate_usage_events(events: Iterable[Any]) -> dict[str, Any]:
    """Aggregate usage-ledger rows into totals plus stable breakdowns.

    Non-mapping rows are ignored. Missing provider/model identifiers collapse
    to ``"unknown"``. Provider and provider/model groups are sorted by name so
    dashboards and tests see the same order for the same data regardless of
    the order the rows were produced. The inputs are never modified.
    """
    totals = _new_bucket()
    by_provider: dict[str, dict[str, Any]] = {}
    by_pair: dict[tuple[str, str], dict[str, Any]] = {}

    for row in events:
        if not hasattr(row, "get") and not hasattr(row, "keys"):
            continue
        provider = str(_field(row, "provider_id") or UNKNOWN)
        model = str(_field(row, "model_id") or UNKNOWN)
        for bucket in (
            totals,
            by_provider.setdefault(provider, _new_bucket()),
            by_pair.setdefault((provider, model), _new_bucket()),
        ):
            _accumulate(bucket, row)

    return {
        "totals": _finalize(totals),
        "by_provider": [
            {"provider": provider, **_finalize(bucket)}
            for provider, bucket in sorted(by_provider.items())
        ],
        "by_provider_model": [
            {"provider": provider, "model": model, **_finalize(bucket)}
            for (provider, model), bucket in sorted(by_pair.items())
        ],
    }
