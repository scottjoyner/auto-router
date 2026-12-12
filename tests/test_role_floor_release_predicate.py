"""Direct contract tests for the pure quality-floor release predicate.

``evaluate_role_floor`` decides whether an in-memory evidence statistics dict
*releases* a model into one advisory role. It is a pure function over plain
dicts: no state, no I/O, no network. These cases pin the predicate directly,
rather than only through ``derive_role``.
"""
from __future__ import annotations

from auto_router.benchmark_qualification import (
    BLOCKING_FAILURE_MODES,
    QUALITY_FLOORS,
    evaluate_role_floor,
)


def _passing_stats() -> dict:
    """Statistics that clear every CODE_QUALIFIED floor except where overridden."""
    return {
        "highest_level_passed": "L4_PATCH",
        "pass_rate": 0.95,
        "grounding_accuracy": 0.95,
        "confidence": 0.9,
        "hard_failure_modes": [],
        # Advisory throughput must never be read by the predicate.
        "tokens_per_second": 999.0,
        "median_tokens_per_second": 999.0,
    }


def test_floor_passes_when_every_axis_meets_the_floor() -> None:
    result = evaluate_role_floor("CODE_QUALIFIED", _passing_stats())

    assert result["role"] == "CODE_QUALIFIED"
    assert result["passed"] is True
    assert result["reasons"] == []
    assert result["throughput_considered"] is False
    assert result["floor"] == QUALITY_FLOORS["CODE_QUALIFIED"]


def test_level_gate_fails_closed_even_with_high_throughput() -> None:
    stats = _passing_stats()
    stats["highest_level_passed"] = "L1_EXACT_GROUNDING"

    result = evaluate_role_floor("CODE_QUALIFIED", stats)

    assert result["passed"] is False
    assert result["reasons"] == [
        "highest passed level L1_EXACT_GROUNDING is below required L4_PATCH"
    ]
    assert result["throughput_considered"] is False
    assert not any("throughput" in reason or "tps" in reason for reason in result["reasons"])


def test_every_quality_axis_reports_its_own_reason() -> None:
    stats = {
        "highest_level_passed": "L0_PROTOCOL",
        "pass_rate": 0.5,
        "grounding_accuracy": 0.4,
        "confidence": 0.3,
        "hard_failure_modes": [],
    }

    reasons = evaluate_role_floor("CODE_QUALIFIED", stats)["reasons"]

    assert reasons == [
        "highest passed level L0_PROTOCOL is below required L4_PATCH",
        "pass_rate 0.5 below 0.8",
        "grounding accuracy 0.4 below 0.8",
        "confidence 0.3 below 0.6",
    ]


def test_confidence_floor_override_raises_the_bar() -> None:
    # Default CODE_QUALIFIED confidence floor is 0.6; the caller may raise it.
    result = evaluate_role_floor(
        "CODE_QUALIFIED", _passing_stats(), confidence_floor=0.95
    )

    assert result["passed"] is False
    assert result["reasons"] == ["confidence 0.9 below 0.95"]


def test_blocking_failure_modes_are_role_specific_deduped_and_sorted() -> None:
    stats = _passing_stats()
    # invalid_patch / test_failure / timeout block CODE; length_truncated does
    # not. The duplicated timeout must be reported once.
    stats["hard_failure_modes"] = [
        "timeout", "invalid_patch", "timeout", "test_failure", "length_truncated",
    ]

    code = evaluate_role_floor("CODE_QUALIFIED", stats)
    assert code["passed"] is False
    assert code["reasons"] == [
        "failure modes blocking this role: invalid_patch, test_failure, timeout"
    ]

    # SCOUT_QUALIFIED has no blocking modes, so the same evidence releases it.
    assert BLOCKING_FAILURE_MODES["SCOUT_QUALIFIED"] == ()
    scout_stats = {
        "highest_level_passed": "L1_EXACT_GROUNDING",
        "pass_rate": 0.6,
        "grounding_accuracy": 0.6,
        "confidence": 0.9,
        "hard_failure_modes": stats["hard_failure_modes"],
    }
    scout = evaluate_role_floor("SCOUT_QUALIFIED", scout_stats)
    assert scout["passed"] is True
    assert scout["reasons"] == []


def test_returned_floor_is_a_copy_not_the_module_table() -> None:
    result = evaluate_role_floor("CODE_QUALIFIED", _passing_stats())

    result["floor"]["min_pass_rate"] = 0.0

    assert QUALITY_FLOORS["CODE_QUALIFIED"]["min_pass_rate"] == 0.8
