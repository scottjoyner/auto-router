"""Pure unit checks for the local logging helpers.

No services, network calls, or fleet topology are involved: these tests build
``LogRecord`` objects directly and exercise only formatting/filtering.
"""
from __future__ import annotations

import json
import logging

from auto_router.logging_utils import CorrelationIdFilter, JsonFormatter


def _record(**extra: object) -> logging.LogRecord:
    record = logging.LogRecord(
        name="auto_router.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="hello %s",
        args=("world",),
        exc_info=None,
    )
    # Pin the timestamp so the emitted JSON is deterministic.
    record.created = 1_700_000_000.0
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_correlation_filter_defaults_missing_id_without_dropping_record() -> None:
    record = _record()
    assert CorrelationIdFilter().filter(record) is True
    assert record.correlation_id == ""


def test_correlation_filter_preserves_existing_id() -> None:
    record = _record(correlation_id="cid-123")
    assert CorrelationIdFilter().filter(record) is True
    assert record.correlation_id == "cid-123"


def test_json_formatter_emits_stable_core_fields() -> None:
    payload = json.loads(JsonFormatter().format(_record()))
    assert payload["ts"] == 1_700_000_000.0
    assert payload["level"] == "INFO"
    assert payload["logger"] == "auto_router.test"
    assert payload["message"] == "hello world"
    assert "correlation_id" not in payload


def test_json_formatter_includes_correlation_and_selected_extra_fields() -> None:
    record = _record(
        correlation_id="cid-123",
        provider="lmstudio",
        model="test-model",
        status_code=200,
        ignored="nope",
    )
    payload = json.loads(JsonFormatter().format(record))
    assert payload["correlation_id"] == "cid-123"
    assert payload["provider"] == "lmstudio"
    assert payload["model"] == "test-model"
    assert payload["status_code"] == 200
    assert "ignored" not in payload
