"""Pure, deterministic provider readiness scoring for advisory diagnostics.

Router health is observed as free-form reports (provider inventory polls, node
reports, swarm health signals). This module turns those reports into a stable,
explainable ranking without constructing a ``PolicyEngine``, reading settings,
probing an endpoint, consulting the clock or mutating the inputs. It is
advisory only: nothing here authorizes a route or changes provider state.

All scores are in ``[0, 1]`` and all ordering is independent of input order
(ties break on the lower-case provider id).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

READY = "ready"
DEGRADED = "degraded"
UNAVAILABLE = "unavailable"

_READY_THRESHOLD = 0.70
_DEGRADED_THRESHOLD = 0.35
_TRUE_TOKENS = frozenset({"1", "true", "yes", "on", "ok", "ready", "healthy"})


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_TOKENS
    return False


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _rate(value: Any, default: float) -> float:
    number = _number(value)
    if number is None:
        return default
    if number > 1.0:  # health/success rates may be expressed as percentages
        number /= 100.0
    return max(0.0, min(1.0, number))


def _provider_id(report: Mapping[str, Any]) -> str:
    for key in ("provider", "name", "id", "hostname"):
        value = report.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return ""


@dataclass(frozen=True)
class ReadinessDecision:
    """Immutable scoring result for a single provider report."""

    provider: str
    score: float
    band: str
    reasons: tuple[str, ...]

    @property
    def usable(self) -> bool:
        return self.band != UNAVAILABLE


def score_report(report: Any) -> ReadinessDecision:
    """Score one provider report. Unsupported values are ignored, never raised."""
    data: Mapping[str, Any] = report if isinstance(report, Mapping) else {}
    provider = _provider_id(data)
    blocked = _flag(data.get("blocked")) or _flag(data.get("block"))
    ok = _flag(data.get("ok"))
    drift = _flag(data.get("drift"))
    reasons: list[str] = []

    if blocked:
        reasons.append("blocked")
    if not ok:
        reasons.append("unreachable")

    if blocked or not ok:
        return ReadinessDecision(provider, 0.0, UNAVAILABLE, tuple(reasons))

    health_raw = data.get("health_score")
    success_raw = data.get("success_rate")
    latency_raw = _number(data.get("latency_ms"))
    models_raw = _number(data.get("model_count"))
    age_raw = _number(data.get("age_seconds"))

    health = _rate(health_raw, 0.5)
    success = _rate(success_raw, 0.5)
    latency_factor = 0.5 if latency_raw is None else max(0.0, min(1.0, 1.0 - latency_raw / 5000.0))
    capacity = 0.5 if models_raw is None else max(0.0, min(1.0, models_raw / 2.0))
    freshness = 1.0 if age_raw is None else max(0.0, min(1.0, 1.0 - age_raw / 600.0))

    score = (
        0.40 * health
        + 0.25 * success
        + 0.15 * latency_factor
        + 0.10 * capacity
        + 0.10 * freshness
    )
    if drift:
        score *= 0.85
        reasons.append("drift")
    if health_raw is None:
        reasons.append("no health evidence")
    if success_raw is None:
        reasons.append("no success evidence")
    if latency_raw is None:
        reasons.append("no latency evidence")
    if models_raw is None:
        reasons.append("no model inventory")
    if age_raw is not None and age_raw > 60:
        reasons.append("aged report")
    if not reasons:
        reasons.append("healthy")

    score = round(max(0.0, min(1.0, score)), 3)
    band = READY if score >= _READY_THRESHOLD and not drift else (
        DEGRADED if score >= _DEGRADED_THRESHOLD else UNAVAILABLE
    )
    return ReadinessDecision(provider, score, band, tuple(reasons))


def rank_providers(
    reports: Iterable[Any],
    *,
    limit: int | None = None,
    require_ready: bool = False,
    allowed: Iterable[str] | None = None,
) -> tuple[ReadinessDecision, ...]:
    """Rank distinct providers by descending score, then by provider id.

    Blank ids and providers outside ``allowed`` are skipped; duplicate ids keep
    the highest scoring report. ``limit <= 0`` yields no decisions. Inputs are
    never modified and no network, settings or clock is consulted.
    """
    allowed_ids = (
        None
        if allowed is None
        else {item for value in allowed if (item := str(value).strip().lower())}
    )
    best: dict[str, ReadinessDecision] = {}
    for report in reports or ():
        decision = score_report(report)
        if not decision.provider:
            continue
        if allowed_ids is not None and decision.provider not in allowed_ids:
            continue
        current = best.get(decision.provider)
        if current is None or (decision.score, decision.band, decision.reasons) > (
            current.score,
            current.band,
            current.reasons,
        ):
            best[decision.provider] = decision
    decisions = sorted(best.values(), key=lambda item: (-item.score, item.provider))
    if require_ready:
        decisions = [item for item in decisions if item.band == READY]
    if limit is not None:
        decisions = decisions[: max(int(limit), 0)]
    return tuple(decisions)


def summarize_readiness(decisions: Iterable[ReadinessDecision]) -> dict[str, int]:
    """Count decisions per band, always including all three band keys."""
    summary = {READY: 0, DEGRADED: 0, UNAVAILABLE: 0}
    for decision in decisions:
        if decision.band in summary:
            summary[decision.band] += 1
    return summary
