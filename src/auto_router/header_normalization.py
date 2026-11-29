"""Pure, deterministic normalization of inbound HTTP header mappings.

The router receives headers from several frontends (FastAPI/Starlette header
objects, plain dicts, tests) whose keys vary in case and separator style. This
module provides a small, side-effect-free layer that canonicalizes those keys
and extracts the ``x-auto-router-*`` metadata block before any routing policy
runs. It performs no I/O, reads no settings, makes no policy/privacy/quota
decisions, and never mutates the mapping it is given.

All lookups are case- and separator-insensitive: ``X-Correlation-ID``,
``x_correlation_id`` and ``x correlation id`` canonicalize to the same key.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

AUTO_ROUTER_HEADER_PREFIX = "x-auto-router-"

_SEPARATORS = re.compile(r"[\s_-]+")


def normalize_header_key(key: Any) -> str:
    """Return the canonical form of a header name (lowercase, hyphenated).

    Whitespace and underscores collapse to hyphens and leading/trailing
    hyphens are dropped. Non-string inputs are coerced with ``str()`` so a
    malformed header key can never raise during normalization.
    """
    cleaned = _SEPARATORS.sub("-", str(key).strip().lower())
    return cleaned.strip("-")


def _header_items(headers: Mapping[str, Any] | Iterable[tuple[str, Any]] | None) -> list[tuple[str, Any]]:
    """Normalize the supported header container shapes into an item list."""
    if headers is None:
        return []
    if hasattr(headers, "items"):
        return list(headers.items())
    return [tuple(item) for item in headers if len(item) == 2]  # type: ignore[arg-type]


def normalize_headers(
    headers: Mapping[str, Any] | Iterable[tuple[str, Any]] | None,
) -> dict[str, str]:
    """Return a new dict with canonical lowercase keys and stripped values.

    Iteration is over sorted original keys, so when two keys canonicalize to
    the same name the lexicographically smaller key wins -- the result is
    stable regardless of insertion order. The input is never mutated.
    """
    normalized: dict[str, str] = {}
    for key, value in sorted(_header_items(headers), key=lambda item: str(item[0])):
        canonical = normalize_header_key(key)
        if not canonical:
            continue
        normalized.setdefault(canonical, str(value).strip())
    return normalized


def get_header(
    headers: Mapping[str, Any] | Iterable[tuple[str, Any]] | None,
    name: str,
    default: str = "",
) -> str:
    """Case/separator-insensitive lookup of a single header value."""
    return normalize_headers(headers).get(normalize_header_key(name), default)


def extract_prefixed_headers(
    headers: Mapping[str, Any] | Iterable[tuple[str, Any]] | None,
    prefix: str,
) -> dict[str, str]:
    """Return headers whose canonical key starts with ``prefix``.

    The canonicalized prefix is stripped from each returned key, so
    ``X-Auto-Router-Request-ID`` becomes ``request-id`` when using the default
    auto-router prefix. Non-string prefixes are handled defensively.
    """
    canonical_prefix = normalize_header_key(prefix).rstrip("-")
    result: dict[str, str] = {}
    for key, value in normalize_headers(headers).items():
        if key.startswith(f"{canonical_prefix}-"):
            result[key[len(canonical_prefix) + 1 :]] = value
    return result


def extract_auto_router_headers(
    headers: Mapping[str, Any] | Iterable[tuple[str, Any]] | None,
) -> dict[str, str]:
    """Extract the auto-router metadata block with prefix stripped."""
    return extract_prefixed_headers(headers, AUTO_ROUTER_HEADER_PREFIX)


def trace_context_from_headers(
    headers: Mapping[str, Any] | Iterable[tuple[str, Any]] | None,
) -> dict[str, str]:
    """Return ``trace_id``/``correlation_id`` using a stable fallback order.

    This centralizes the header-reading logic used elsewhere in the router; it
    only normalizes and selects values and never generates new identifiers.
    """
    normalized = normalize_headers(headers)
    request_id = normalized.get(f"{AUTO_ROUTER_HEADER_PREFIX}request-id", "")
    trace_id = normalized.get("x-trace-id") or normalized.get("x-correlation-id") or request_id
    correlation_id = normalized.get("x-correlation-id") or normalized.get("x-trace-id") or request_id
    return {"trace_id": trace_id, "correlation_id": correlation_id}
