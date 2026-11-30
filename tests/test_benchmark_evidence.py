"""Hermetic tests for pure benchmark evidence scoring.

Only plain dictionaries, strings and floats are used: no network, settings,
providers, databases, filesystem or runtime health is involved.
"""

from __future__ import annotations

from copy import deepcopy

from auto_router.benchmark_evidence import (
    BenchmarkScore,
    best_evidence,
    evidence_gap,
    normalize_family,
    rank_evidence,
    score_evidence,
)


def test_normalize_family_canonicalizes_aliases_and_metadata() -> None:
    assert normalize_family(" SUMMARIZE ") == "summarization"
    assert normalize_family("code-review") == "coding"
    assert normalize_family("Reasoning/Tasks") == "reasoning_tasks"
    assert normalize_family({"task_family": "tools"}) == "tool_use"
    assert normalize_family({"workload_class": "compact"}) == "compression"
    assert normalize_family({"task_kind": "context"}) == "long_context"
    assert normalize_family(None) == "general"
    assert normalize_family("") == "general"
    assert normalize_family({"family": "custom"}) == "custom"


def test_score_evidence_blends_utility_quality_and_confidence() -> None:
    score = score_evidence(
        "model-a",
        {
            "family": "coding",
            "utility_score": 0.8,
            "quality_score": 0.5,
            "quality_confidence": 0.9,
            "tokens_per_second": 12.5,
            "quality_floor_passed": True,
        },
    )
    assert score == BenchmarkScore(
        identifier="model-a",
        family="coding",
        measured=True,
        floor_passed=True,
        utility=0.8,
        quality=0.5,
        confidence=0.9,
        tokens_per_second=12.5,
        score=0.36,
    )
    assert score.eligible


def test_score_evidence_applies_confidence_floor_and_clamps_negatives() -> None:
    sparse = score_evidence(
        " spiky ",
        {"utility_score": 1.0, "quality_score": 1.0, "quality_confidence": 0.0},
        "coding",
    )
    assert sparse.identifier == "spiky"
    assert sparse.family == "coding"
    assert sparse.score == 0.25
    assert sparse.tokens_per_second is None
    negative = score_evidence("neg", {"utility_score": -2, "quality_score": -1})
    assert negative.utility == 0.0 and negative.quality == 0.0 and negative.score == 0.0


def test_score_evidence_handles_unmeasured_and_malformed_records() -> None:
    for evidence in (
        None,
        42,
        "not-a-mapping",
        {},
        {"utility_score": "oops"},
        {"utility_score": True},
    ):
        score = score_evidence("x", evidence)
        assert not score.measured
        assert score.score == 0.0
        assert score.floor_passed and not score.eligible
    numeric_string = score_evidence("s", {"utility_score": "0.5", "quality_score": 0.5})
    assert numeric_string.measured and numeric_string.score == 0.0625
    non_finite = score_evidence("nan", {"utility_score": float("nan")})
    assert not non_finite.measured


def test_quality_floor_failure_is_not_eligible() -> None:
    score = score_evidence(
        "bad",
        {"utility_score": 0.9, "quality_score": 0.9, "quality_floor_passed": False},
    )
    assert score.measured and not score.floor_passed and not score.eligible


def test_rank_evidence_is_deterministic_and_order_independent() -> None:
    entries = [
        (
            "b",
            {
                "utility_score": 0.5,
                "quality_score": 0.8,
                "quality_confidence": 1.0,
                "quality_floor_passed": True,
            },
        ),
        (
            "a",
            {
                "utility_score": 0.5,
                "quality_score": 0.8,
                "quality_confidence": 1.0,
                "quality_floor_passed": True,
            },
        ),
        ("c", {}),
        (
            "z",
            {
                "utility_score": 0.1,
                "quality_score": 1.0,
                "quality_confidence": 1.0,
                "quality_floor_passed": False,
            },
        ),
    ]
    expected = ["a", "b", "c"]
    assert [score.identifier for score in rank_evidence(entries)] == expected
    assert [score.identifier for score in rank_evidence(list(reversed(entries)))] == expected
    with_failures = rank_evidence(entries, include_failed=True)
    assert with_failures[-1].identifier == "z"
    eligible_only = rank_evidence(entries, include_unmeasured=False)
    assert [score.identifier for score in eligible_only] == ["a", "b"]


def test_rank_evidence_uses_throughput_as_tiebreaker() -> None:
    entries = [
        (
            "slow",
            {
                "utility_score": 0.5,
                "quality_score": 1.0,
                "tokens_per_second": 2,
                "quality_floor_passed": True,
            },
        ),
        (
            "fast",
            {
                "utility_score": 0.5,
                "quality_score": 1.0,
                "tokens_per_second": 20,
                "quality_floor_passed": True,
            },
        ),
    ]
    assert [score.identifier for score in rank_evidence(entries)] == ["fast", "slow"]


def test_best_evidence_and_gap_ignore_unmeasured_and_failed_records() -> None:
    entries = [
        ("fallback", {}),
        ("failed", {"utility_score": 1.0, "quality_score": 1.0, "quality_floor_passed": False}),
        (
            "best",
            {
                "utility_score": 0.9,
                "quality_score": 0.8,
                "quality_confidence": 0.8,
                "quality_floor_passed": True,
            },
        ),
        (
            "weak",
            {
                "utility_score": 0.4,
                "quality_score": 0.5,
                "quality_confidence": 0.5,
                "quality_floor_passed": True,
            },
        ),
    ]
    best = best_evidence(entries, "coding")
    assert best is not None and best.identifier == "best" and best.family == "coding"
    weak = score_evidence("weak", entries[3][1], "coding")
    assert evidence_gap(weak, best) == round(best.score - weak.score, 6)
    assert evidence_gap(weak, None) is None
    assert best_evidence([], "coding") is None


def test_helpers_do_not_mutate_evidence() -> None:
    evidence = {"utility_score": 0.7, "quality_score": 0.6, "quality_confidence": 0.9}
    snapshot = deepcopy(evidence)
    score_evidence("a", evidence)
    rank_evidence([("a", evidence), ("b", {})])
    best_evidence([("a", evidence)])
    assert evidence == snapshot
