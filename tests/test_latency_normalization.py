"""Hermetic tests for pure provider latency normalization.

Only tiny in-memory numbers, tuples and dicts are used: no network, settings,
environment, clock, filesystem or provider state is involved.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from auto_router.latency_normalization import (
    FAST,
    NORMAL,
    SLOW,
    UNKNOWN,
    clean_sample,
    fold_ema,
    latency_band,
    latency_score,
    normalized_cost,
    rank_providers,
    summarize_samples,
)


def test_clean_sample_bounds_values_and_ignores_unusable_evidence() -> None:
    assert clean_sample(" 250 ") == 250.0
    assert clean_sample(-5) == 0.0
    assert clean_sample("999999", max_ms=1000) == 1000.0
    assert clean_sample(999999, max_ms=-1) == 25000.0
    for invalid in (True, False, "n/a", None, float("nan"), float("inf"), object()):
        assert clean_sample(invalid) is None


def test_fold_ema_matches_router_math_and_survives_spikes() -> None:
    assert fold_ema(None, 500) == 500.0
    assert fold_ema(500, 1000) == pytest.approx(650.0)
    assert fold_ema(500, "n/a") == 500.0
    assert fold_ema(None, "n/a") == 0.0
    # A 25s spike is capped before folding, so the EMA can recover later.
    assert fold_ema(500, 10**9) == pytest.approx(7850.0)
    assert fold_ema(500, 800, alpha=0) == 500.0
    assert fold_ema(500, 800, alpha=1) == 800.0
    assert fold_ema(500, 800, alpha=5) == 800.0


def test_cost_score_and_band_use_a_shared_baseline() -> None:
    assert normalized_cost(4000) == 2.0
    assert normalized_cost(None) == 3.0
    assert normalized_cost("bad", baseline_ms=0) == 3.0
    assert latency_score(0) == 1.0
    assert latency_score(2000) == 0.5
    assert latency_score(8000) == pytest.approx(0.2)
    assert latency_score(None) == 0.0
    assert latency_band(500) == FAST
    assert latency_band(2000) == NORMAL
    assert latency_band(5000) == SLOW
    assert latency_band("bad") == UNKNOWN


def test_summarize_samples_skips_invalid_entries_deterministically() -> None:
    summary = summarize_samples([100, 200, "n/a", 300, -1, True])
    assert (summary.count, summary.min_ms, summary.median_ms) == (4, 0.0, 150.0)
    assert (summary.p90_ms, summary.max_ms) == (300.0, 300.0)
    empty = summarize_samples([])
    assert empty.count == 0 and empty.max_ms == 0.0


def test_rank_providers_is_order_independent_and_filtered() -> None:
    observations = {"beta": 4000, "alpha": 800, "gamma": "n/a", "delta": 6000}
    original = deepcopy(observations)
    ranked = rank_providers(observations)
    assert [item.provider for item in ranked] == ["alpha", "beta", "delta", "gamma"]
    assert rank_providers(list(observations.items())) == ranked
    assert rank_providers(list(reversed(list(observations.items())))) == ranked
    assert observations == original

    assert ranked[0].band == FAST and ranked[0].known
    assert ranked[1].score == pytest.approx(1 / 3)
    assert ranked[-1].band == UNKNOWN and ranked[-1].score == 0.0
    allowed = rank_providers(observations, allowed=[" ALPHA ", "gamma"])
    assert [item.provider for item in allowed] == ["alpha", "gamma"]
    assert [item.provider for item in rank_providers(observations, require_known=True)] == [
        "alpha",
        "beta",
        "delta",
    ]
    assert rank_providers(observations, limit=1) == ranked[:1]
    assert rank_providers(observations, limit=0) == ()


def test_rank_providers_merges_duplicates_and_accepts_records() -> None:
    records = [
        {"provider": "node-b", "latency_ms": 2000},
        {"name": "node-a", "latencies": [3000, 1000]},
        {"owner": "node-c", "latency_ms": "bad"},
        {"provider": "", "latency_ms": 10},
        42,
    ]
    ranked = rank_providers(records)
    assert [item.provider for item in ranked] == ["node-a", "node-b", "node-c"]
    assert ranked[0].median_ms == 2000.0
    assert ranked[0].score == ranked[1].score
    assert rank_providers(None) == ()
    assert rank_providers("not-observations") == ()
