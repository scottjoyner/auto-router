"""Hermetic proof: a successful 200 transport is not an accepted Task receipt.

No real queue, SQLite file, or network is touched. Decision outcomes are
injected as plain row dicts through a fake connection, so this exercises only
the accounting in ``UsageLedger.counterfactual_summary`` added by a4a7dc9:
``transport_completed`` counts ``status=completed`` rows while
``accepted_task_completions`` stays null and ``task_receipt_verification``
stays NOT_CHECKED because the ledger joins no authoritative AssistX receipt.
"""

from __future__ import annotations

from auto_router.ledger import UsageLedger


def _outcome(decision_id: str, *, status: str, realized_regret: float | None = None) -> dict:
    """One counterfactual decision row, as the summary query would return it."""
    return {
        "decision_id": decision_id,
        "request_id": f"req-{decision_id}",
        "stage": "final",
        "chosen_provider": "local",
        "chosen_model": "model",
        "chosen_json": '{"provider": "local"}',
        "candidates_json": '[{"provider": "local"}]',
        "rejections_json": "[]",
        "predicted_regret": 0.0,
        "realized_value_per_hour": realized_regret,
        "realized_regret": realized_regret,
        "status": status,
        "latency_ms": 200,
        "error_type": None if status != "failed" else "ConnectionError",
        "created_at": 1,
        "updated_at": 1,
    }


class _InjectedRows:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def fetchall(self) -> list[dict]:
        return [dict(row) for row in self._rows]


class _NoDbConnection:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def __enter__(self) -> "_NoDbConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def execute(self, _sql: str, _params=()) -> _InjectedRows:
        return _InjectedRows(self._rows)


class _InjectedOutcomeLedger(UsageLedger):
    """Bypass __init__ so no DB path is created and no SQL/IO ever runs."""

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def _connect(self) -> _NoDbConnection:
        return _NoDbConnection(self._rows)


def test_injected_transport_success_is_not_receipt_accepted_work():
    rows = [
        _outcome("t1", status="completed", realized_regret=0.0),
        _outcome("t2", status="completed", realized_regret=-1.5),
        _outcome("t3", status="completed", realized_regret=None),
        _outcome("f1", status="failed"),
        _outcome("f2", status="failed"),
        _outcome("p1", status="selected"),
    ]
    summary = _InjectedOutcomeLedger(rows).counterfactual_summary()["summary"]

    # Disjoint transport accounting: only status=completed / status=failed.
    assert summary["decisions"] == 6
    assert summary["transport_completed"] == 3
    assert summary["completed"] == 3  # compatibility alias, transport only
    assert summary["failed"] == 2
    assert summary["terminal"] == 5
    assert summary["pending"] == 1
    assert summary["terminal"] + summary["pending"] == summary["decisions"]

    # Three successful 200 transports still assert zero accepted work.
    assert summary["accepted_task_completions"] is None
    assert summary["task_receipt_verification"] == "NOT_CHECKED"

    # Invalid-latency/missing-rate successes are excluded from realized regret.
    assert summary["avg_realized_regret"] == -0.75


def test_injected_failed_and_spurious_value_never_become_accepted_work():
    rows = [
        _outcome("f1", status="failed"),
        _outcome("f2", status="failed", realized_regret=99.0),  # spurious counter
    ]
    report = _InjectedOutcomeLedger(rows).counterfactual_summary()
    summary = report["summary"]

    assert summary["completed"] == 0
    assert summary["transport_completed"] == 0
    assert summary["failed"] == 2
    assert summary["accepted_task_completions"] is None
    assert summary["task_receipt_verification"] == "NOT_CHECKED"
    assert summary["avg_realized_regret"] is None  # failed rows never become work
