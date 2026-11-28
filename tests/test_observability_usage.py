"""Hermetic coverage for correlation-aware usage observability.

The ledger uses a temporary SQLite file (no external DB service), and the route
helpers are exercised with in-memory fakes (no HTTP, Redis, or provider calls).
"""
from __future__ import annotations

import asyncio
from dataclasses import fields
from types import SimpleNamespace

import pytest

import auto_router.main as main_module
from auto_router.ledger import UsageEvent, UsageLedger
from auto_router.tracing_utils import trace_id_var


class RecordingLedger:
    """In-memory stand-in that records how the endpoint queries the ledger."""

    def __init__(self, recent: list[dict] | None = None):
        self.recent = recent or []
        self.calls: list[dict] = []
        self.summary_calls = 0

    def summary(self) -> dict:
        self.summary_calls += 1
        return {"totals": {"requests": 1}}

    def recent_events(self, **kwargs) -> list[dict]:
        self.calls.append(kwargs)
        return self.recent


class RecordingUsageLedger(RecordingLedger):
    def __init__(self):
        super().__init__()
        self.events: list[UsageEvent] = []
        self.samples: list = []

    def record(self, event: UsageEvent) -> None:
        self.events.append(event)

    def record_runtime_sample(self, sample) -> None:
        self.samples.append(sample)


@pytest.fixture
def record_usage():
    """The base recorder, bypassing main_live's global route-event wrapper.

    Importing other test modules installs a wrapper around main._record_usage;
    these tests target the recorder itself and must not depend on that patch.
    """
    func = main_module._record_usage
    if getattr(main_module, "_route_event_patch_installed", False):
        for cell in func.__closure__ or ():
            try:
                candidate = cell.cell_contents
            except ValueError:
                continue
            if callable(candidate) and getattr(candidate, "__name__", None) == "_record_usage":
                return candidate
    return func


def _ledger(tmp_path, name: str = "usage.sqlite3") -> UsageLedger:
    return UsageLedger(f"sqlite:///{tmp_path / name}")


def _event(request_id: str, **overrides) -> UsageEvent:
    values = {
        "request_id": request_id,
        "provider_id": "local",
        "model_id": "local/model",
        "route": "chat_completions",
        "priority": "interactive",
        "stage": "final",
    }
    values.update(overrides)
    return UsageEvent(**values)


def test_usage_event_keeps_legacy_positional_constructor() -> None:
    """The pre-correlation six-argument constructor must still bind correctly."""
    names = [field.name for field in fields(UsageEvent)]
    assert names[:6] == [
        "request_id", "provider_id", "model_id", "route", "priority", "stage"
    ]

    event = UsageEvent(
        "req-legacy", "local", "local/model", "chat_completions", "interactive", "final",
        input_tokens=7,
    )

    assert event.request_id == "req-legacy"
    assert event.provider_id == "local"
    assert event.model_id == "local/model"
    assert event.route == "chat_completions"
    assert event.priority == "interactive"
    assert event.stage == "final"
    assert event.correlation_id is None
    assert event.node_id is None
    assert event.input_tokens == 7


def test_legacy_usage_event_kwargs_round_trip_through_ledger(tmp_path) -> None:
    ledger = _ledger(tmp_path)
    ledger.record(
        UsageEvent(
            request_id="req-legacy",
            provider_id="local",
            model_id="local/model",
            route="chat_completions",
            priority="interactive",
            stage="final",
            input_tokens=2,
            output_tokens=1,
            total_tokens=3,
            status_code=200,
        )
    )

    row = ledger.recent_events()[0]

    assert row["provider_id"] == "local"
    assert row["model_id"] == "local/model"
    assert row["route"] == "chat_completions"
    assert row["total_tokens"] == 3
    assert row["correlation_id"] is None
    assert row["node_id"] is None


def test_recent_events_filters_exact_correlation_id(tmp_path) -> None:
    ledger = _ledger(tmp_path)
    ledger.record(_event("r1", correlation_id="corr-a", node_id="node-1"))
    ledger.record(_event("r2", correlation_id="corr-a", node_id="node-1"))
    ledger.record(_event("r3", correlation_id="corr-ab"))
    ledger.record(_event("r4", correlation_id=None))
    ledger.record(_event("r5", correlation_id="corr-a", node_id="node-2"))

    filtered = ledger.recent_events(correlation_id="corr-a")

    assert [row["request_id"] for row in filtered] == ["r5", "r2", "r1"]
    assert all(row["correlation_id"] == "corr-a" for row in filtered)
    assert {row["node_id"] for row in filtered} == {"node-1", "node-2"}
    assert len(ledger.recent_events()) == 5
    assert ledger.recent_events(correlation_id="corr") == []  # no substring matches


def test_recent_events_binds_malformed_correlation_id_as_literal(tmp_path) -> None:
    """A crafted filter cannot widen the result set (SQL injection is inert)."""
    ledger = _ledger(tmp_path)
    ledger.record(_event("r1", correlation_id="corr-a"))

    assert ledger.recent_events(correlation_id="corr-a' OR 1=1 --") == []
    assert [row["request_id"] for row in ledger.recent_events(correlation_id="corr-a")] == ["r1"]


def test_admin_usage_normalizes_correlation_filter(monkeypatch) -> None:
    fake = RecordingLedger([{"request_id": "r1"}])
    monkeypatch.setattr(main_module, "state", SimpleNamespace(ledger=fake))

    result = asyncio.run(main_module.admin_usage(limit=3, correlation_id="  corr-a  "))

    assert fake.calls == [{"limit": 3, "correlation_id": "corr-a"}]
    assert fake.summary_calls == 1
    assert result == {"summary": {"totals": {"requests": 1}}, "recent": [{"request_id": "r1"}]}


@pytest.mark.parametrize("raw", [None, "", "   ", "\t\n"])
def test_admin_usage_drops_blank_correlation_filter(monkeypatch, raw) -> None:
    fake = RecordingLedger()
    monkeypatch.setattr(main_module, "state", SimpleNamespace(ledger=fake))

    asyncio.run(main_module.admin_usage(correlation_id=raw))

    assert fake.calls == [{"limit": 50, "correlation_id": None}]


def test_admin_usage_truncates_overlong_correlation_filter(monkeypatch) -> None:
    fake = RecordingLedger()
    monkeypatch.setattr(main_module, "state", SimpleNamespace(ledger=fake))

    asyncio.run(main_module.admin_usage(correlation_id=("x" * 300) + "  "))

    assert fake.calls == [{"limit": 50, "correlation_id": "x" * 256}]


def test_admin_usage_returns_only_correlated_rows(tmp_path, monkeypatch) -> None:
    ledger = _ledger(tmp_path)
    ledger.record(_event("r1", correlation_id="corr-a"))
    ledger.record(_event("r2", correlation_id="corr-b"))
    monkeypatch.setattr(main_module, "state", SimpleNamespace(ledger=ledger))

    result = asyncio.run(main_module.admin_usage(correlation_id=" corr-a "))

    assert [row["request_id"] for row in result["recent"]] == ["r1"]


def _request(metadata: dict) -> SimpleNamespace:
    return SimpleNamespace(
        request_id="req-1",
        route="chat_completions",
        priority=SimpleNamespace(value="interactive"),
        metadata=metadata,
    )


def _context(node_id: str = " node-7 ") -> SimpleNamespace:
    return SimpleNamespace(
        canonical_provider_name=lambda provider: provider,
        provider_for=lambda canonical: SimpleNamespace(node_id=node_id),
    )


def test_record_usage_prefers_trace_id_over_metadata(monkeypatch, record_usage) -> None:
    fake = RecordingUsageLedger()
    monkeypatch.setattr(main_module, "state", SimpleNamespace(ledger=fake, context=_context()))
    token = trace_id_var.set("  corr-from-trace  ")
    try:
        record_usage(
            _request({"correlation_id": "corr-from-metadata"}),
            "local", "local/model", "final",
            SimpleNamespace(dimensions={"tokens": 1}, input_tokens=10, total_tokens=10),
            200, 10, usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )
    finally:
        trace_id_var.reset(token)

    event = fake.events[0]
    assert event.correlation_id == "corr-from-trace"
    assert event.node_id == "node-7"
    assert len(fake.samples) == 1


def test_record_usage_falls_back_to_metadata_correlation(monkeypatch, record_usage) -> None:
    fake = RecordingUsageLedger()
    monkeypatch.setattr(main_module, "state", SimpleNamespace(ledger=fake, context=_context()))
    token = trace_id_var.set("")
    try:
        record_usage(
            _request({"correlation_id": "  corr-from-metadata  "}),
            "local", "local/model", "final",
            SimpleNamespace(dimensions={}, input_tokens=1, total_tokens=1),
            200, 10, usage={},
        )
    finally:
        trace_id_var.reset(token)

    assert fake.events[0].correlation_id == "corr-from-metadata"


def test_record_usage_survives_broken_context_lookup(monkeypatch, record_usage) -> None:
    """A malformed/unknown provider must not drop the usage event."""
    fake = RecordingUsageLedger()
    broken_context = SimpleNamespace(
        canonical_provider_name=lambda provider: (_ for _ in ()).throw(RuntimeError("unknown")),
        provider_for=lambda canonical: None,
    )
    monkeypatch.setattr(main_module, "state", SimpleNamespace(ledger=fake, context=broken_context))
    token = trace_id_var.set("corr-a")
    try:
        record_usage(
            _request({}), "missing", "missing/model", "final",
            SimpleNamespace(dimensions={}, input_tokens=1, total_tokens=1),
            500, 10, usage={},
        )
    finally:
        trace_id_var.reset(token)

    assert len(fake.events) == 1
    assert fake.events[0].correlation_id == "corr-a"
    assert fake.events[0].node_id is None
