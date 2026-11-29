"""Hermetic tests for pure inbound header normalization."""

from __future__ import annotations

from auto_router.header_normalization import (
    extract_auto_router_headers,
    extract_prefixed_headers,
    get_header,
    normalize_header_key,
    normalize_headers,
    trace_context_from_headers,
)


def test_normalize_header_key_collapses_case_and_separators() -> None:
    assert normalize_header_key("X-Correlation-ID") == "x-correlation-id"
    assert normalize_header_key("x_correlation_id") == "x-correlation-id"
    assert normalize_header_key("  X Correlation ID  ") == "x-correlation-id"
    assert normalize_header_key("--x--trace--id--") == "x-trace-id"


def test_normalize_headers_canonicalizes_and_strips() -> None:
    raw = {"X-Trace-ID": "  abc123  ", "x_correlation_id": "req-9"}

    assert normalize_headers(raw) == {
        "x-trace-id": "abc123",
        "x-correlation-id": "req-9",
    }


def test_normalize_headers_is_deterministic_on_collisions() -> None:
    # Both keys canonicalize to the same name; the lexicographically smaller
    # original key ("X-Trace-ID" < "x-trace-id") wins in either insertion order.
    first = normalize_headers({"x-trace-id": "lower", "X-Trace-ID": "upper"})
    second = normalize_headers({"X-Trace-ID": "upper", "x-trace-id": "lower"})

    assert first == second == {"x-trace-id": "upper"}


def test_normalize_headers_drops_empty_keys_and_never_mutates() -> None:
    raw = {"": "ignored", "  ": "also ignored", "X-Real": "value"}
    before = dict(raw)

    assert normalize_headers(raw) == {"x-real": "value"}
    assert raw == before


def test_normalize_headers_accepts_pair_iterables_and_none() -> None:
    assert normalize_headers([("X-A", "1"), ("X_B", "2")]) == {"x-a": "1", "x-b": "2"}
    assert normalize_headers(None) == {}


def test_get_header_is_case_and_separator_insensitive() -> None:
    raw = {"X-Correlation-ID": "abc", "x_trace_id": "xyz"}

    assert get_header(raw, "x-correlation-id") == "abc"
    assert get_header(raw, "X_Trace_ID") == "xyz"
    assert get_header(raw, "missing") == ""
    assert get_header(raw, "missing", default="fallback") == "fallback"


def test_extract_prefixed_headers_strips_prefix() -> None:
    raw = {
        "X-Auto-Router-Request-ID": "req-1",
        "X-Auto-Router-Profile": "auto/code",
        "X-Trace-ID": "ignored",
    }

    assert extract_prefixed_headers(raw, "x-auto-router-") == {
        "request-id": "req-1",
        "profile": "auto/code",
    }


def test_extract_auto_router_headers_ignores_unrelated_headers() -> None:
    raw = {
        "X-Auto-Router-Stage": "refine",
        "x_auto_router_request_id": "req-2",
        "Authorization": "Bearer token",
    }

    assert extract_auto_router_headers(raw) == {
        "stage": "refine",
        "request-id": "req-2",
    }
    assert extract_auto_router_headers({"X-Other": "v"}) == {}


def test_trace_context_fallback_order_is_stable() -> None:
    both = {"X-Trace-ID": "trace", "X-Correlation-ID": "corr", "X-Auto-Router-Request-ID": "req"}
    only_request = {"X_Auto_Router_Request_ID": "req-only"}

    assert trace_context_from_headers(both) == {"trace_id": "trace", "correlation_id": "corr"}
    assert trace_context_from_headers(only_request) == {
        "trace_id": "req-only",
        "correlation_id": "req-only",
    }
    assert trace_context_from_headers({}) == {"trace_id": "", "correlation_id": ""}


def test_helpers_are_pure_and_repeatable() -> None:
    raw = {"X-Auto-Router-Profile": "auto/code", "X-Trace-ID": "trace"}
    before = dict(raw)

    first = normalize_headers(raw)
    assert first == normalize_headers(raw)
    assert extract_auto_router_headers(raw) == extract_auto_router_headers(raw)
    assert trace_context_from_headers(raw) == trace_context_from_headers(raw)
    assert raw == before

    # Mutating the returned dict must not affect the source mapping.
    first["x-trace-id"] = "changed"
    assert raw["X-Trace-ID"] == "trace"
