"""Hermetic contract test for ``UsageEvent`` constructor compatibility.

Only the dataclass constructor is exercised here -- no UsageLedger, SQLite file,
or network.  Safe under the SWAP_RESERVE_LOW launch hold (static checks only).
"""

from dataclasses import fields

from auto_router.ledger import UsageEvent

# The pre-observability constructor (through 6efe747) required exactly these
# six fields; commit 50fd16a inserted correlation_id/node_id as required
# positional fields and 06eac03 moved them to the tail with ``= None`` defaults.
LEGACY_FIELDS = ("request_id", "provider_id", "model_id", "route", "priority", "stage")
INJECTED_FIELDS = ("correlation_id", "node_id")


def _legacy_kwargs(**overrides):
    kwargs = dict(
        request_id="req-1",
        provider_id="local",
        model_id="local/model",
        route="chat_completions",
        priority="interactive",
        stage="final",
    )
    kwargs.update(overrides)
    return kwargs


def test_legacy_keyword_caller_need_not_supply_new_fields():
    event = UsageEvent(**_legacy_kwargs())
    assert event.correlation_id is None
    assert event.node_id is None
    assert event.provider_id == "local"
    assert event.model_id == "local/model"


def test_injected_new_fields_are_recorded_without_disturbing_legacy_fields():
    event = UsageEvent(**_legacy_kwargs(), correlation_id="corr-42", node_id="x1-370")
    assert event.correlation_id == "corr-42"
    assert event.node_id == "x1-370"
    assert event.request_id == "req-1"
    assert event.route == "chat_completions"


def test_injected_fields_are_optional_trailing_fields():
    all_fields = fields(UsageEvent)
    names = [field.name for field in all_fields]
    assert tuple(names[:6]) == LEGACY_FIELDS
    for name in INJECTED_FIELDS:
        assert name in names
        assert all_fields[names.index(name)].default is None


def test_new_shape_accepts_legacy_and_new_fields_together():
    event = UsageEvent(
        **_legacy_kwargs(),
        correlation_id="corr-9",
        node_id="beelink",
        input_tokens=10,
        output_tokens=5,
        total_tokens=15,
        status_code=200,
        latency_ms=250,
    )
    assert event.correlation_id == "corr-9"
    assert event.node_id == "beelink"
    assert (event.input_tokens, event.output_tokens, event.total_tokens) == (10, 5, 15)
    assert (event.status_code, event.latency_ms) == (200, 250)
