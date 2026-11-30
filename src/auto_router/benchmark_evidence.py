"""Pure, deterministic benchmark evidence scoring for routing explanations.

``benchmark_routing_policy._benchmark_key`` orders candidates from per-task-family
benchmark evidence, while ``model_value.build_value_matrix`` blends quality
evidence with runtime measurements. This module extracts the scoring and
ordering rules into immutable, side-effect-free data so offline tooling,
dashboards and tests can reason about benchmark evidence without constructing
a ``PolicyEngine``, reading settings, probing a runtime or consulting health.

It is advisory only: nothing here authorizes or changes a route, performs I/O,
or mutates the evidence it is given. All ordering is independent of input
order.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_FAMILY_SEPARATORS = str.maketrans({"-": "_", " ": "_", "/": "_"})

_FAMILY_ALIASES: dict[str, str] = {
    "code": "coding",
    "code_review": "coding",
    "research": "reasoning",
    "analysis": "reasoning",
    "tools": "tool_use",
    "tool": "tool_use",
    "summary": "summarization",
    "summarize": "summarization",
    "compress": "compression",
    "compact": "compression",
    "extract": "extraction",
    "parse": "extraction",
    "context": "long_context",
}

_MIN_CONFIDENCE = 0.25
_SCORE_DIGITS = 6


def normalize_family(value: Any) -> str:
    """Canonicalize a task-family label, alias or metadata mapping.

    Strings are lower-cased and separators are normalized; unknown labels are
    preserved verbatim. A mapping is inspected for the common family keys.
    Missing or unsupported values become ``"general"`` rather than raising.
    """
    if isinstance(value, Mapping):
        for key in ("task_family", "workload_class", "task_kind", "family"):
            if value.get(key):
                return normalize_family(value[key])
        return "general"
    if not isinstance(value, str):
        return "general"
    token = "_".join(
        part for part in value.strip().lower().translate(_FAMILY_SEPARATORS).split("_") if part
    )
    return _FAMILY_ALIASES.get(token, token) or "general"


def _finite_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _non_negative(value: Any) -> float:
    return max(0.0, _finite_float(value))


def _is_measured(evidence: Mapping[str, Any]) -> bool:
    raw = evidence.get("utility_score")
    if raw is None or isinstance(raw, bool):
        return False
    try:
        return math.isfinite(float(raw))
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True)
class BenchmarkScore:
    """Immutable, explained score for one model's evidence in one family."""

    identifier: str
    family: str
    measured: bool
    floor_passed: bool
    utility: float
    quality: float
    confidence: float
    tokens_per_second: float | None
    score: float

    @property
    def eligible(self) -> bool:
        """True when measured evidence passed the quality floor."""
        return self.measured and self.floor_passed


def score_evidence(
    identifier: Any,
    evidence: Any = None,
    family: Any = None,
) -> BenchmarkScore:
    """Score one evidence record without mutating it.

    The score is ``utility * quality * max(confidence, 0.25)``: utility and
    quality are clamped at zero, and confidence has a floor so a single sparse
    sample is not treated as worthless. Unmeasured records score zero and never
    raise on malformed values; ``rank_evidence`` adds them as explicit
    fallbacks instead of treating them as eligible measured evidence.
    """
    record: Mapping[str, Any] = evidence if isinstance(evidence, Mapping) else {}
    family_name = (
        normalize_family(family) if family is not None else normalize_family(record.get("family"))
    )
    measured = _is_measured(record)
    utility = _non_negative(record.get("utility_score"))
    quality = _non_negative(record.get("quality_score"))
    confidence = _non_negative(record.get("quality_confidence"))
    tps_raw = record.get("tokens_per_second")
    tps: float | None = (
        _non_negative(tps_raw)
        if isinstance(tps_raw, (int, float)) and not isinstance(tps_raw, bool)
        else None
    )
    floor_passed = True if not measured else record.get("quality_floor_passed") is True
    score = utility * quality * max(confidence, _MIN_CONFIDENCE) if measured else 0.0
    return BenchmarkScore(
        identifier=str(identifier).strip(),
        family=family_name,
        measured=measured,
        floor_passed=floor_passed,
        utility=round(utility, _SCORE_DIGITS),
        quality=round(quality, _SCORE_DIGITS),
        confidence=round(confidence, _SCORE_DIGITS),
        tokens_per_second=tps,
        score=round(score, _SCORE_DIGITS),
    )


def _score_key(score: BenchmarkScore) -> tuple[Any, ...]:
    return (-score.score, -(score.tokens_per_second or 0.0), score.identifier)


def rank_evidence(
    entries: Iterable[tuple[Any, Any]],
    family: Any = None,
    *,
    include_unmeasured: bool = True,
    include_failed: bool = False,
) -> list[BenchmarkScore]:
    """Rank ``(identifier, evidence)`` pairs deterministically.

    Eligible measured evidence comes first, then unmeasured fallbacks (by
    identifier), then optional quality-floor failures. Ties are resolved by
    identifier, so input order never affects the result.
    """
    scores = [score_evidence(identifier, evidence, family) for identifier, evidence in entries]
    eligible = [score for score in scores if score.eligible]
    ranked = sorted(eligible, key=_score_key)
    if include_unmeasured:
        ranked.extend(
            sorted((score for score in scores if not score.measured), key=lambda s: s.identifier)
        )
    if include_failed:
        failed = (score for score in scores if score.measured and not score.floor_passed)
        ranked.extend(sorted(failed, key=_score_key))
    return ranked


def best_evidence(
    entries: Iterable[tuple[Any, Any]],
    family: Any = None,
) -> BenchmarkScore | None:
    """Return the highest-scoring eligible record, or ``None`` if there is none."""
    eligible = [score_evidence(identifier, evidence, family) for identifier, evidence in entries]
    eligible = [score for score in eligible if score.eligible]
    return min(eligible, key=_score_key) if eligible else None


def evidence_gap(score: BenchmarkScore, best: BenchmarkScore | None) -> float | None:
    """Score shortfall against the fleet best; ``None`` when there is no best."""
    if best is None:
        return None
    return round(best.score - score.score, _SCORE_DIGITS)
