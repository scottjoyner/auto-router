"""Hermetic coverage for the pure recent-probe history parsing helpers.

``_flatten_recent_history`` and ``_node_recent_history`` normalize recent
service/provider scan rows for the ops dashboard. They must stay deterministic
and side-effect free (no network, no database), so these tests pin ``time.time``
and feed them plain in-memory dictionaries.
"""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace

from auto_router.ops_dashboard_routes import _flatten_recent_history, _node_recent_history

NOW = 1_700_000_000


def _patch_now(monkeypatch) -> None:
    monkeypatch.setattr("auto_router.ops_dashboard_routes.time.time", lambda: NOW)


def _report(provider: str, recent: list[dict]) -> dict:
    return {"provider": provider, "recent": recent}


def test_flatten_recent_history_normalizes_and_sorts(monkeypatch) -> None:
    _patch_now(monkeypatch)
    summary = [
        _report(
            "alpha",
            [
                {
                    "fetched_at": NOW - 10,
                    "latency_ms": 12,
                    "model_count": "3",
                    "drift": 0,
                    "ok": 1,
                    "error": None,
                },
                {
                    "fetched_at": NOW - 30,
                    "latency_ms": 8,
                    "model_count": 2,
                    "drift": 1,
                    "ok": 0,
                    "error": "timeout",
                },
            ],
        ),
        _report(
            "beta",
            [
                {
                    "fetched_at": NOW - 20,
                    "latency_ms": 5,
                    "model_count": 4,
                    "drift": False,
                    "ok": True,
                }
            ],
        ),
    ]

    rows = _flatten_recent_history(summary)

    assert [row["provider"] for row in rows] == ["alpha", "beta", "alpha"]
    assert rows[0] == {
        "provider": "alpha",
        "fetched_at": NOW - 10,
        "age_seconds": 10,
        "latency_ms": 12,
        "model_count": 3,
        "drift": False,
        "ok": True,
        "error": None,
    }
    assert rows[1]["age_seconds"] == 20
    assert rows[2]["age_seconds"] == 30
    assert rows[2]["error"] == "timeout"


def test_flatten_recent_history_caps_per_provider_and_total(monkeypatch) -> None:
    _patch_now(monkeypatch)
    summary = [
        _report("p", [{"fetched_at": NOW - i, "model_count": i} for i in range(5)]),
        _report("q", [{"fetched_at": NOW - 100 - i} for i in range(5)]),
    ]

    rows = _flatten_recent_history(summary, limit=4)

    assert len(rows) == 4
    assert Counter(row["provider"] for row in rows) == {"p": 3, "q": 1}


def test_flatten_recent_history_defaults_and_future_timestamps(monkeypatch) -> None:
    _patch_now(monkeypatch)

    rows = _flatten_recent_history([_report("p", [{"fetched_at": NOW + 50}])])

    assert rows[0]["age_seconds"] == 0
    assert rows[0]["model_count"] == 0
    assert rows[0]["drift"] is False
    assert rows[0]["ok"] is False
    assert rows[0]["latency_ms"] is None
    assert rows[0]["error"] is None


def test_flatten_recent_history_handles_empty_inputs(monkeypatch) -> None:
    _patch_now(monkeypatch)

    assert _flatten_recent_history([]) == []
    assert _flatten_recent_history([_report("p", [])]) == []
    assert _flatten_recent_history([{"provider": "p"}]) == []


def test_node_recent_history_matches_canonical_provider_keys(monkeypatch) -> None:
    _patch_now(monkeypatch)
    providers = [
        SimpleNamespace(provider=" Alpha "),
        SimpleNamespace(provider="beta"),
        SimpleNamespace(provider="missing"),
    ]
    health = {
        "alpha": _report(
            "alpha",
            [{"fetched_at": NOW - 5, "latency_ms": 9, "model_count": 2, "drift": 0, "ok": 1}],
        ),
        "beta": _report(
            "beta",
            [{"fetched_at": NOW - 2, "latency_ms": 3, "model_count": 1, "drift": 1, "ok": 0}],
        ),
    }

    rows = _node_recent_history(providers, health)

    assert [row["provider"] for row in rows] == ["beta", "alpha"]
    assert rows[0] == {
        "provider": "beta",
        "fetched_at": NOW - 2,
        "age_seconds": 2,
        "latency_ms": 3,
        "model_count": 1,
        "drift": True,
        "ok": False,
    }
    assert "error" not in rows[0]
    assert len(rows) == 2


def test_node_recent_history_caps_per_provider_and_total(monkeypatch) -> None:
    _patch_now(monkeypatch)
    providers = [SimpleNamespace(provider="p"), SimpleNamespace(provider="q")]
    health = {
        "p": _report("p", [{"fetched_at": NOW - i} for i in range(6)]),
        "q": _report("q", [{"fetched_at": NOW - 100 - i} for i in range(6)]),
    }

    rows = _node_recent_history(providers, health, limit=4)

    assert len(rows) == 4
    assert Counter(row["provider"] for row in rows) == {"p": 3, "q": 1}


def test_node_recent_history_skips_unknown_and_empty_reports(monkeypatch) -> None:
    _patch_now(monkeypatch)
    providers = [SimpleNamespace(provider="x"), SimpleNamespace(provider="y")]
    health = {"x": _report("x", []), "y": _report("y", [{}])}

    rows = _node_recent_history(providers, health)

    assert len(rows) == 1
    assert rows[0]["provider"] == "y"
    assert rows[0]["fetched_at"] == 0
    assert rows[0]["age_seconds"] == NOW
