"""Hermetic tests for pure provider readiness scoring.

Only small dictionaries and in-memory values are used: no network, settings,
providers, clock, filesystem or environment access is involved.
"""

from __future__ import annotations

from copy import deepcopy

from auto_router.provider_readiness import (
    DEGRADED,
    READY,
    UNAVAILABLE,
    rank_providers,
    score_report,
    summarize_readiness,
)


def _healthy(provider: str, **overrides: object) -> dict[str, object]:
    report: dict[str, object] = {
        "provider": provider,
        "ok": True,
        "health_score": 95,
        "success_rate": 0.98,
        "latency_ms": 120,
        "model_count": 3,
        "age_seconds": 5,
    }
    report.update(overrides)
    return report


def test_score_report_rewards_healthy_evidence_and_is_immutable() -> None:
    report = _healthy("node-a")
    original = deepcopy(report)
    decision = score_report(report)
    assert report == original
    assert decision.provider == "node-a"
    assert decision.band == READY
    assert decision.score > 0.85
    assert decision.usable
    assert decision.reasons == ("healthy",)


def test_score_report_handles_percentages_drift_and_missing_evidence() -> None:
    drifted = score_report(_healthy("node-b", drift="yes", health_score="85", success_rate="90"))
    assert 0 < drifted.score < score_report(_healthy("node-b")).score
    assert "drift" in drifted.reasons

    sparse = score_report({"name": "  node-c  ", "ok": "true"})
    assert sparse.provider == "node-c"
    assert sparse.band == DEGRADED
    assert "no health evidence" in sparse.reasons
    assert "no model inventory" in sparse.reasons


def test_score_report_blocks_unreachable_and_malformed_values() -> None:
    blocked = score_report(_healthy("node-d", blocked="yes"))
    assert blocked.score == 0.0 and blocked.band == UNAVAILABLE and blocked.reasons == ("blocked",)
    offline = score_report(_healthy("node-e", ok=False))
    assert offline.score == 0.0 and offline.band == UNAVAILABLE
    assert offline.reasons == ("unreachable",)
    weird = score_report(
        {
            "provider": 42,
            "ok": "true",
            "health_score": "n/a",
            "success_rate": float("nan"),
            "latency_ms": object(),
            "model_count": -4,
            "age_seconds": 10_000,
        }
    )
    assert weird.provider == ""
    assert 0.0 <= weird.score <= 1.0
    assert score_report(None).band == UNAVAILABLE


def test_rank_providers_is_deterministic_filtered_and_non_mutating() -> None:
    reports = [
        _healthy("beta", health_score=20),
        _healthy("alpha", health_score=90),
        _healthy("gamma", health_score=90),
        _healthy("delta", ok=False),
        {"provider": "", "ok": True},
    ]
    original = deepcopy(reports)
    forward = rank_providers(reports)
    reversed_order = rank_providers(list(reversed(reports)))
    assert forward == reversed_order
    assert [item.provider for item in forward] == ["alpha", "gamma", "beta", "delta"]
    assert [item.provider for item in forward[:2]] == ["alpha", "gamma"]
    assert reports == original

    assert [item.provider for item in rank_providers(reports, allowed=["GAMMA ", "delta"])] == [
        "gamma",
        "delta",
    ]
    assert [item.provider for item in rank_providers(reports, require_ready=True)] == [
        "alpha",
        "gamma",
    ]
    assert rank_providers(reports, limit=0) == ()
    assert rank_providers(None) == ()


def test_rank_providers_keeps_best_duplicate_and_summarizes_bands() -> None:
    reports = [
        _healthy("node", health_score=60),
        _healthy("node", health_score=100),
        _healthy("other", ok=False),
    ]
    ranked = rank_providers(reports)
    assert len(ranked) == 2
    assert ranked[0].score == score_report(reports[1]).score
    assert summarize_readiness(ranked) == {READY: 1, DEGRADED: 0, UNAVAILABLE: 1}
    assert summarize_readiness([]) == {READY: 0, DEGRADED: 0, UNAVAILABLE: 0}
