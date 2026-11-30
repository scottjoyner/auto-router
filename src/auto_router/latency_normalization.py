"""Pure, deterministic normalization of provider latency observations.

The live router folds measured round-trip latencies into a per-owner EMA and
turns that EMA into a balance-sort cost. This module extracts only that *math*:
it works on plain numbers and mappings, never reads settings, the environment,
the clock, the filesystem or the network, and never mutates its inputs. It is
advisory -- it does not authorize or change any route. All results are immutable
and independent of input order.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from statistics import median
from typing import Any

FAST = "fast"
NORMAL = "normal"
SLOW = "slow"
UNKNOWN = "unknown"

BASELINE_MS = 2000.0
MAX_SAMPLE_MS = 25000.0
EMA_ALPHA = 0.3
UNMEASURED_COST = 3.0


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _ceiling(max_ms: Any) -> float:
    value = _finite(max_ms)
    if value is None or value < 0.0:
        return MAX_SAMPLE_MS
    return value


def clean_sample(value: Any, *, max_ms: float = MAX_SAMPLE_MS) -> float | None:
    """Return a finite, non-negative, bounded latency observation.

    Booleans, non-numeric strings, NaN and infinities are unmeasurable (``None``).
    Negative values clamp to zero; values above ``max_ms`` clamp to ``max_ms`` so
    one stalled request cannot dominate an advisory ranking.
    """
    number = _finite(value)
    if number is None:
        return None
    return min(max(0.0, number), _ceiling(max_ms))


def fold_ema(
    previous: Any,
    sample: Any,
    *,
    alpha: float = EMA_ALPHA,
    max_ms: float = MAX_SAMPLE_MS,
) -> float:
    """Fold one observation into an EMA without touching router state.

    An invalid sample leaves a known EMA unchanged (and yields ``0.0`` when no
    EMA exists yet). The weight is clamped to ``[0, 1]``.
    """
    ceiling = _ceiling(max_ms)
    prior = _finite(previous)
    prior = None if prior is None else min(max(0.0, prior), ceiling)
    observation = clean_sample(sample, max_ms=ceiling)
    weight = _finite(alpha)
    weight = EMA_ALPHA if weight is None else min(1.0, max(0.0, weight))

    if observation is None:
        return prior if prior is not None else 0.0
    if prior is None:
        return observation
    return weight * observation + (1.0 - weight) * prior


def normalized_cost(
    value: Any,
    *,
    baseline_ms: float = BASELINE_MS,
    max_ms: float = MAX_SAMPLE_MS,
) -> float:
    """Latency in baseline units for balance sorting (unmeasured nodes pay 3.0)."""
    baseline = _finite(baseline_ms)
    if baseline is None or baseline <= 0.0:
        baseline = BASELINE_MS
    sample = clean_sample(value, max_ms=max_ms)
    return UNMEASURED_COST if sample is None else sample / baseline


def latency_score(
    value: Any,
    *,
    baseline_ms: float = BASELINE_MS,
    max_ms: float = MAX_SAMPLE_MS,
) -> float:
    """Bounded quality score in ``[0, 1]``; ``0.0`` means no usable evidence."""
    sample = clean_sample(value, max_ms=max_ms)
    if sample is None:
        return 0.0
    baseline = _finite(baseline_ms)
    if baseline is None or baseline <= 0.0:
        baseline = BASELINE_MS
    return baseline / (baseline + sample)


def latency_band(
    value: Any,
    *,
    baseline_ms: float = BASELINE_MS,
    max_ms: float = MAX_SAMPLE_MS,
) -> str:
    """Classify a sample as fast (<= half a baseline) or slow (>= two baselines)."""
    sample = clean_sample(value, max_ms=max_ms)
    if sample is None:
        return UNKNOWN
    baseline = _finite(baseline_ms)
    if baseline is None or baseline <= 0.0:
        baseline = BASELINE_MS
    if sample <= baseline / 2.0:
        return FAST
    if sample >= baseline * 2.0:
        return SLOW
    return NORMAL


@dataclass(frozen=True)
class LatencySummary:
    """Order-independent descriptive statistics for valid latency samples."""

    count: int
    min_ms: float
    median_ms: float
    p90_ms: float
    max_ms: float


def summarize_samples(samples: Iterable[Any], *, max_ms: float = MAX_SAMPLE_MS) -> LatencySummary:
    """Summarize valid samples; invalid ones are skipped, not treated as zeros."""
    values = sorted(
        value
        for value in (clean_sample(item, max_ms=max_ms) for item in samples or ())
        if value is not None
    )
    if not values:
        return LatencySummary(0, 0.0, 0.0, 0.0, 0.0)
    rank = max(1, math.ceil(0.9 * len(values)))
    return LatencySummary(
        count=len(values),
        min_ms=values[0],
        median_ms=median(values),
        p90_ms=values[rank - 1],
        max_ms=values[-1],
    )


@dataclass(frozen=True)
class LatencyDecision:
    """Immutable advisory latency ranking for one provider."""

    provider: str
    median_ms: float
    cost: float
    score: float
    band: str

    @property
    def known(self) -> bool:
        return self.band != UNKNOWN


def _observations(raw: Any) -> Iterable[tuple[str, Any]]:
    """Yield ``(provider, samples)`` pairs from a mapping or record iterable."""
    if isinstance(raw, Mapping):
        for name, samples in raw.items():
            yield str(name).strip().lower(), samples
        return
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
        return
    for record in raw:
        if isinstance(record, Mapping):
            name = record.get("provider", record.get("name", record.get("owner")))
            samples = record.get("latencies", record.get("latency_ms", record.get("samples")))
            yield str(name).strip().lower() if name is not None else "", samples
        elif isinstance(record, tuple) and len(record) == 2:
            yield str(record[0]).strip().lower(), record[1]


def rank_providers(
    observations: Any,
    *,
    baseline_ms: float = BASELINE_MS,
    max_ms: float = MAX_SAMPLE_MS,
    allowed: Iterable[str] | None = None,
    require_known: bool = False,
    limit: int | None = None,
) -> tuple[LatencyDecision, ...]:
    """Rank providers by latency quality (best first, then provider id).

    Accepts a ``provider -> sample(s)`` mapping, ``(provider, sample(s))`` pairs
    or records with a ``provider`` and ``latency_ms``/``latencies`` field. Samples
    for repeated providers are merged, so input order cannot affect the result.
    Blank ids are skipped and ``limit <= 0`` yields no decisions.
    """
    allowed_ids = (
        None
        if allowed is None
        else {item for value in allowed if (item := str(value).strip().lower())}
    )
    grouped: dict[str, list[float]] = {}
    for provider, raw in _observations(observations):
        if not provider or (allowed_ids is not None and provider not in allowed_ids):
            continue
        is_collection = isinstance(raw, (list, tuple, set, frozenset)) and not isinstance(raw, str)
        samples = raw if is_collection else [raw]
        bucket = grouped.setdefault(provider, [])
        bucket.extend(
            value
            for value in (clean_sample(item, max_ms=max_ms) for item in samples)
            if value is not None
        )

    decisions: list[LatencyDecision] = []
    for provider, values in grouped.items():
        sample = median(values) if values else None
        decisions.append(
            LatencyDecision(
                provider=provider,
                median_ms=sample if sample is not None else 0.0,
                cost=normalized_cost(sample, baseline_ms=baseline_ms, max_ms=max_ms),
                score=latency_score(sample, baseline_ms=baseline_ms, max_ms=max_ms),
                band=latency_band(sample, baseline_ms=baseline_ms, max_ms=max_ms),
            )
        )
    decisions.sort(key=lambda item: (-item.score, item.provider))
    if require_known:
        decisions = [item for item in decisions if item.known]
    if limit is not None:
        try:
            count = max(int(limit), 0)
        except (TypeError, ValueError):
            count = 0
        decisions = decisions[:count]
    return tuple(decisions)
