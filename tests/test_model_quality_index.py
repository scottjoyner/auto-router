"""Offline, in-memory contract tests for the pure model_quality_index helper.

model_quality_index shapes aggregate_quality() output into a per-(node, model)
index used by model_value.build_value_matrix. It performs no I/O, model load,
network call, DB write or clock read; these fixtures are plain dicts.
"""

from __future__ import annotations

from auto_router.quality_evidence import model_quality_index


def _row(
    node: object, model: object, family: str, score: float, confidence: float, count: int
) -> dict:
    return {
        "node_id": node,
        "model_id": model,
        "task_family": family,
        "quality_score": score,
        "confidence": confidence,
        "sample_count": count,
    }


def test_empty_or_missing_entries_yield_empty_index() -> None:
    assert model_quality_index({}) == {}
    assert model_quality_index({"entries": []}) == {}
    assert model_quality_index({"entries": None}) == {}


def test_score_is_sample_weighted_but_confidence_is_unweighted() -> None:
    index = model_quality_index(
        {
            "entries": [
                _row("n1", "m", "coding", 1.0, 1.0, 3),
                _row("n1", "m", "reasoning", 0.0, 0.4, 1),
            ]
        }
    )

    assert index == {
        ("n1", "m"): {
            "quality_score": 0.75,  # (1.0*3 + 0.0*1) / 4
            "quality_confidence": 0.7,  # (1.0 + 0.4) / 2, not weighted
            "quality_sample_count": 4,
            "task_families": ["coding", "reasoning"],
        }
    }


def test_zero_total_sample_count_fails_closed_without_division_error() -> None:
    index = model_quality_index({"entries": [_row("n2", "m", "coding", 0.9, 1.0, 0)]})

    assert index[("n2", "m")]["quality_score"] == 0.0
    assert index[("n2", "m")]["quality_sample_count"] == 0


def test_ids_are_string_coerced_and_groups_stay_separate() -> None:
    index = model_quality_index(
        {
            "entries": [
                _row(1, 2, "tool_use", 0.5, 0.5, 2),
                _row("1", "2", "extraction", 0.1, 0.1, 2),
                _row("other", "2", "coding", 1.0, 1.0, 1),
            ]
        }
    )

    assert set(index) == {("1", "2"), ("other", "2")}
    assert index[("1", "2")]["quality_score"] == 0.3
    assert index[("1", "2")]["quality_sample_count"] == 4
    assert index[("1", "2")]["task_families"] == ["extraction", "tool_use"]
    assert index[("other", "2")]["quality_score"] == 1.0


def test_task_families_are_sorted_and_duplicates_preserved() -> None:
    index = model_quality_index(
        {
            "entries": [
                _row("n", "m", "zebra", 1.0, 1.0, 1),
                _row("n", "m", "alpha", 1.0, 1.0, 1),
                _row("n", "m", "alpha", 1.0, 1.0, 1),
            ]
        }
    )

    assert index[("n", "m")]["task_families"] == ["alpha", "alpha", "zebra"]
