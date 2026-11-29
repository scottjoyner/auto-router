"""Hermetic tests for pure usage-ledger aggregation.

No network, settings, providers, database, clock or filesystem is involved:
only plain in-memory mappings and generators.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from auto_router.usage_ledger import UNKNOWN, aggregate_usage_events


def _event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "request_id": "r1",
        "provider_id": "beelink",
        "model_id": "lfm3",
        "route": "chat",
        "priority": "normal",
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
        "status_code": 200,
        "latency_ms": 100,
        "quota_units": {},
    }
    event.update(overrides)
    return event


def test_empty_events_produce_empty_stable_summary() -> None:
    summary = aggregate_usage_events([])
    assert summary == {
        "totals": {
            "requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "successes": 0,
            "failures": 0,
            "avg_latency_ms": 0,
            "quota_units": {},
        },
        "by_provider": [],
        "by_provider_model": [],
    }


def test_totals_sum_tokens_requests_and_successes() -> None:
    summary = aggregate_usage_events(
        [
            _event(),
            _event(input_tokens="7", output_tokens=3, total_tokens="10", latency_ms=300),
            _event(status_code=503, error_type="provider_error"),
        ]
    )
    totals = summary["totals"]
    assert totals["requests"] == 3
    assert totals["input_tokens"] == 27
    assert totals["output_tokens"] == 13
    assert totals["total_tokens"] == 40
    assert totals["successes"] == 2
    assert totals["failures"] == 1
    assert totals["avg_latency_ms"] == 167


def test_success_rule_tolerates_missing_and_malformed_status_codes() -> None:
    summary = aggregate_usage_events(
        [
            _event(status_code=None),
            _event(status_code="not-a-number"),
            _event(status_code=302),
            _event(status_code=404),
            _event(status_code=500),
            _event(status_code=200, error_message="boom"),
            _event(status_code=500, error_type=None, error_message=None),
        ]
    )
    assert summary["totals"]["successes"] == 3
    assert summary["totals"]["failures"] == 4


def test_quota_units_accept_mappings_json_and_skip_malformed_values() -> None:
    summary = aggregate_usage_events(
        [
            _event(quota_units={"tokens": 4, "requests": 1}),
            _event(quota_units='{"tokens": "2.5", "bad": "nope"}'),
            _event(quota_units="[]"),
            _event(quota_units=None),
        ]
    )
    assert summary["totals"]["quota_units"] == {"requests": 1.0, "tokens": 6.5}


def test_breakdowns_are_sorted_and_use_unknown_fallbacks() -> None:
    events = [
        _event(provider_id="zulu", model_id="m2", input_tokens=2, total_tokens=2),
        _event(provider_id="alpha", model_id="m1", input_tokens=3, total_tokens=3),
        _event(provider_id="zulu", model_id="m1", input_tokens=4, total_tokens=4),
        _event(provider_id=None, model_id=None, input_tokens=5, total_tokens=5),
        _event(provider_id="", model_id="", input_tokens=6, total_tokens=6),
    ]
    summary = aggregate_usage_events(events)
    assert [row["provider"] for row in summary["by_provider"]] == ["alpha", UNKNOWN, "zulu"]
    assert summary["by_provider"][1]["requests"] == 2
    assert [(row["provider"], row["model"]) for row in summary["by_provider_model"]] == [
        ("alpha", "m1"),
        (UNKNOWN, UNKNOWN),
        ("zulu", "m1"),
        ("zulu", "m2"),
    ]
    assert summary["by_provider_model"][1]["total_tokens"] == 11


def test_ordering_does_not_change_the_summary() -> None:
    events = [
        _event(provider_id="b", model_id="m", latency_ms=200),
        _event(provider_id="a", model_id="n", latency_ms=100),
        _event(provider_id="b", model_id="n", latency_ms=50),
    ]
    forward = aggregate_usage_events(events)
    reverse = aggregate_usage_events(reversed(events))
    assert forward == reverse


def test_generator_input_is_supported() -> None:
    events = (_event(provider_id=f"p{i}") for i in range(3))
    summary = aggregate_usage_events(events)
    assert summary["totals"]["requests"] == 3
    assert [row["provider"] for row in summary["by_provider"]] == ["p0", "p1", "p2"]


def test_malformed_rows_are_skipped_without_raising() -> None:
    summary = aggregate_usage_events(
        [None, 17, "garbage", object(), _event(), {"provider_id": "x", "total_tokens": None}]
    )
    assert summary["totals"]["requests"] == 2
    assert summary["totals"]["total_tokens"] == 15
    assert [row["provider"] for row in summary["by_provider"]] == ["beelink", "x"]


def test_non_numeric_counters_and_latencies_are_ignored() -> None:
    summary = aggregate_usage_events(
        [
            _event(
                input_tokens="bad",
                output_tokens=None,
                total_tokens=[],
                latency_ms="slow",
            ),
            _event(latency_ms="250"),
        ]
    )
    assert summary["totals"]["input_tokens"] == 10
    assert summary["totals"]["output_tokens"] == 5
    assert summary["totals"]["total_tokens"] == 15
    assert summary["totals"]["avg_latency_ms"] == 250


def test_inputs_are_not_mutated() -> None:
    events = [
        _event(quota_units={"tokens": 2}),
        _event(provider_id=None, model_id=None, quota_units={"tokens": 3}),
    ]
    original = deepcopy(events)
    first = aggregate_usage_events(events)
    aggregate_usage_events(events)
    assert events == original
    assert first == aggregate_usage_events(events)


def test_mapping_like_rows_without_get_are_accepted() -> None:
    class Row:
        def __init__(self, values: dict[str, Any]) -> None:
            self.values = values

        def keys(self) -> Any:
            return self.values.keys()

        def __getitem__(self, key: str) -> Any:
            return self.values[key]

    summary = aggregate_usage_events([Row(_event(provider_id="sqlite-row"))])
    assert summary["by_provider"][0]["provider"] == "sqlite-row"
    assert summary["totals"]["total_tokens"] == 15
