import pytest

from auto_router.benchmark_planner import build_benchmark_plan
from auto_router.quality_evidence import aggregate_quality, outcome_quality


def test_outcome_quality_honors_validation_acceptance_and_repairs() -> None:
    score, reasons = outcome_quality({
        "success": True,
        "validation_passed": True,
        "retry_path": ["repair"],
        "metadata": {"quality_score": 0.95, "user_accepted": True},
    })

    assert score == 0.855
    assert "explicit evaluator score" in reasons
    assert "user accepted" in reasons


def test_quality_aggregation_is_task_specific() -> None:
    evidence = aggregate_quality([
        {
            "model": "qwen",
            "node_id": "x1",
            "success": True,
            "validation_passed": True,
            "created_at": "2026-07-29T00:00:00+00:00",
            "metadata": {"task_family": "code", "quality_score": 0.9},
        },
        {
            "model": "qwen",
            "node_id": "x1",
            "success": False,
            "validation_passed": False,
            "created_at": "2026-07-29T01:00:00+00:00",
            "metadata": {"task_family": "summarize"},
        },
    ])

    entries = {row["task_family"]: row for row in evidence["entries"]}
    assert entries["coding"]["quality_score"] == 0.9
    assert entries["summarization"]["quality_score"] == 0.15


def test_benchmark_plan_only_targets_loaded_models_and_never_loads() -> None:
    matrix = {
        "entries": [
            {"node_id": "x1", "model_id": "hot", "loaded": True, "online": True, "sample_count": 0},
            {"node_id": "x1", "model_id": "cold", "loaded": False, "online": True, "sample_count": 0},
        ]
    }
    plan = build_benchmark_plan(matrix, {"entries": []})

    assert plan["requests"]
    assert {row["model_id"] for row in plan["requests"]} == {"hot"}
    assert all(row["execution_mode"] == "dry_run" for row in plan["requests"])
    assert all(row["requires_model_load"] is False for row in plan["requests"])
    assert plan["auto_load_allowed"] is False


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -float("inf"), "bad"])
def test_invalid_evaluator_score_uses_execution_proxy(invalid):
    score, reasons = outcome_quality({"success": False, "metadata": {"quality_score": invalid}})
    assert score == 0.15
    assert "explicit evaluator score" not in reasons
    assert "invalid evaluator score" in reasons


def test_valid_evaluator_score_preserved():
    score, reasons = outcome_quality({"success": False, "metadata": {"quality_score": 0.6}})
    assert score == 0.6
    assert "explicit evaluator score" in reasons


@pytest.mark.parametrize("invalid", [-3, "oops"])
def test_invalid_repair_count_uses_retry_path(invalid):
    score, reasons = outcome_quality({"success": False, "retry_path": ["retry"], "metadata": {"quality_score": 0.5, "repair_count": invalid}})
    assert score == 0.45
    assert "1 repair attempts" in reasons


def test_quality_latest_observation_compares_absolute_times():
    timestamps = ["2026-12-01T01:00:00+05:00", "2026-12-01T00:30:00+00:00"]
    events = [{"model": "m", "node_id": "n", "success": True, "created_at": t} for t in timestamps]
    assert aggregate_quality(events)["entries"][0]["last_observed_at"] == timestamps[1]


@pytest.mark.parametrize("invalid", [float("nan"), float("inf")])
def test_benchmark_invalid_confidence_requires_review(invalid):
    from datetime import datetime, UTC
    matrix = {"entries": [{"node_id": "n", "model_id": "m", "loaded": True, "online": True, "sample_count": 3}]}
    quality = {"entries": [{"node_id": "n", "model_id": "m", "task_family": "coding", "confidence": invalid, "last_observed_at": datetime.now(UTC).isoformat()}]}
    req = [r for r in build_benchmark_plan(matrix, quality)["requests"] if r["task_family"] == "coding"]
    assert len(req) == 1 and "low quality confidence" in req[0]["reasons"]
