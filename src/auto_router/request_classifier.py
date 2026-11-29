"""Pure, deterministic normalization of request classification signals.

Several router subsystems read overlapping, free-form hints from an inference
request: the benchmark task-family helper, the task-contract classifier and the
profile-fit intent classifier. Each canonicalizes those hints a little
differently, which makes diagnostics and offline comparisons brittle. This
module provides one *normalization-only* view of those signals: it canonicalizes
format and friendly aliases, resolves precedence between hint sources and
produces a stable fingerprint -- without making any routing, privacy, quota or
policy decision.

The helper is intentionally duck-typed: it accepts a Mapping or any object with
attributes (for example ``RouterRequest``), reads only the documented signal
fields, performs no I/O, reads no settings, never contacts a provider and never
mutates its input. All ordering is independent of input order.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_SEPARATORS = re.compile(r"[\s\-_.]+")
_LIST_SEPARATORS = re.compile(r"[,\s]+")

# Normalization aliases only. They make equivalent spellings compare equal;
# they are advisory and never authorize or change a route.
_FAMILY_ALIASES = {
    "code": "coding",
    "codes": "coding",
    "implementation": "coding",
    "research": "reasoning",
    "search": "reasoning",
    "analysis": "reasoning",
    "analyses": "reasoning",
    "code_review": "review",
    "review": "review",
    "tool": "tool_use",
    "tools": "tool_use",
    "function_call": "tool_use",
    "function_calling": "tool_use",
    "summary": "summarization",
    "summarize": "summarization",
    "summarise": "summarization",
    "compress": "compression",
    "compact": "compression",
    "extract": "extraction",
    "parse": "extraction",
    "context": "long_context",
    "embedding": "embedding",
    "embeddings": "embedding",
}

_KIND_ALIASES = {
    "coding": "code",
    "implementation": "code",
    "patch": "code",
    "refactor": "code",
    "summarization": "refinement",
    "summary": "refinement",
    "summarize": "refinement",
    "rewrite": "refinement",
    "refine": "refinement",
    "polish": "refinement",
    "ops": "operations",
    "deploy": "operations",
    "deployment": "operations",
    "diagnostic": "operations",
}

_ROUTE_ALIASES = {
    "chat": "chat_completions",
    "chat_completion": "chat_completions",
    "response": "responses",
    "completion": "completions",
    "embedding": "embeddings",
}

_PRIORITY_ALIASES = {
    "urgent": "high",
    "medium": "normal",
    "real_time": "interactive",
    "realtime": "interactive",
    "deferred": "low",
    "repo_critical": "repo_critical",
}

# Only used when no explicit family hint is present. Prefixes are matched
# case-insensitively and never override metadata or a top-level hint.
_MODEL_FAMILY_HINTS: tuple[tuple[str, str], ...] = (
    ("auto/summarize", "summarization"),
    ("auto/summary", "summarization"),
    ("auto/compress", "compression"),
    ("auto/compact", "compression"),
    ("auto/extract", "extraction"),
    ("auto/code", "coding"),
    ("auto/review", "review"),
    ("auto/iterate", "review"),
    ("auto/flash", "reasoning"),
    ("auto/embed", "embedding"),
)

_FALSE_TEXT = frozenset({"", "0", "false", "no", "off", "none", "null"})


def _text(value: Any) -> str:
    """Coerce a value to text defensively; malformed values become empty."""
    if value is None:
        return ""
    try:
        return str(value).strip()
    except Exception:  # pragma: no cover - hostile __str__ implementations
        return ""


def normalize_token(value: Any, aliases: Mapping[str, str] | None = None) -> str:
    """Canonicalize a token: lower-case, underscore-separated, alias-resolved.

    Non-string inputs are coerced, unsupported values never raise, and unknown
    tokens are preserved verbatim in canonical form.
    """
    # Structured hints are flattened into text so a malformed mapping/list
    # never raises and still produces a stable, order-independent token.
    if isinstance(value, Mapping):
        value = " ".join(f"{_text(k)} {_text(v)}" for k, v in value.items())
    elif isinstance(value, (set, frozenset)):
        value = " ".join(sorted(_text(item) for item in value))
    elif isinstance(value, (list, tuple)):
        value = " ".join(_text(item) for item in value)
    token = _SEPARATORS.sub("_", _text(value).lower()).strip("_")
    return (aliases or {}).get(token, token)


def normalize_family(value: Any) -> str:
    return normalize_token(value, _FAMILY_ALIASES)


def normalize_kind(value: Any) -> str:
    return normalize_token(value, _KIND_ALIASES)


def normalize_route(value: Any) -> str:
    return normalize_token(value, _ROUTE_ALIASES)


def normalize_priority(value: Any) -> str:
    return normalize_token(value, _PRIORITY_ALIASES)


def model_family(value: Any) -> str:
    """Return the canonical ``auto/``-style prefix of a model identifier.

    ``Auto/Code-v2`` and ``auto/code`` both yield ``auto``; a model without a
    separator is normalized in full. Empty input yields an empty string.
    """
    raw = _text(value).lower()
    if not raw:
        return ""
    prefix = raw.split("/", 1)[0] if "/" in raw else raw
    return normalize_token(prefix)


def normalize_capability_tokens(value: Any) -> frozenset[str]:
    """Canonicalize capability labels for stable comparison/fingerprinting.

    This performs separator/alias-free token normalization only; it is *not* the
    capability eligibility mapping in :mod:`auto_router.model_capability`.
    Strings, iterables and mappings with truthy keys are all accepted.
    """
    if value is None:
        return frozenset()
    if isinstance(value, str):
        parts: Iterable[Any] = _LIST_SEPARATORS.split(value.strip())
    elif isinstance(value, Mapping):
        if "capabilities" in value or "caps" in value:
            return normalize_capability_tokens(value.get("capabilities", value.get("caps")))
        parts = [key for key, flag in value.items() if flag]
    elif isinstance(value, (list, tuple, set, frozenset)):
        parts = value
    else:
        return frozenset()
    return frozenset(token for part in parts if (token := normalize_token(part)))


def _as_bool(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = _text(value).lower()
    if text in _FALSE_TEXT:
        return False
    if isinstance(value, (list, tuple, set, frozenset, Mapping)):
        return bool(value)
    return True


def _first(names: tuple[str, ...], sources: tuple[Mapping[str, Any], ...]) -> Any:
    """Return the first present, non-empty value across the ordered sources."""
    for source in sources:
        for name in names:
            if name in source and _text(source[name]):
                return source[name]
    return None


def _sources(request: Any) -> tuple[Mapping[str, Any], ...]:
    """Build the ordered lookup views for a mapping or attribute request."""
    if isinstance(request, Mapping):
        top = request
    else:
        top = {
            name: getattr(request, name)
            for name in (
                "task_family",
                "workload_class",
                "family",
                "task_kind",
                "kind",
                "category",
                "route",
                "route_type",
                "endpoint",
                "model",
                "priority",
                "tools",
                "local_only",
                "required_capabilities",
                "capabilities",
                "metadata",
                "raw_body",
            )
            if hasattr(request, name)
        }
    metadata = top.get("metadata")
    raw_body = top.get("raw_body")
    views: list[Mapping[str, Any]] = []
    if isinstance(metadata, Mapping):
        views.append(metadata)
    views.append(top)
    if isinstance(raw_body, Mapping):
        views.append(raw_body)
    return tuple(views)


@dataclass(frozen=True)
class RequestClassification:
    """Immutable, normalized classification signals for one request."""

    family: str
    kind: str
    route: str
    model_family: str
    priority: str
    tools: bool
    local_only: bool
    capabilities: frozenset[str] = frozenset()
    fingerprint: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "capabilities", frozenset(self.capabilities))
        if not self.fingerprint:
            object.__setattr__(self, "fingerprint", classification_fingerprint(self))

    def as_dict(self) -> dict[str, Any]:
        """Return a stable JSON-serializable view (fingerprint excluded)."""
        return {
            "capabilities": sorted(self.capabilities),
            "family": self.family,
            "kind": self.kind,
            "local_only": self.local_only,
            "model_family": self.model_family,
            "priority": self.priority,
            "route": self.route,
            "tools": self.tools,
        }


def classification_fingerprint(signals: RequestClassification) -> str:
    """Stable SHA-256 of the normalized signals, independent of input order."""
    encoded = json.dumps(
        signals.as_dict(),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_request_signals(request: Any) -> RequestClassification:
    """Normalize the classification signals of a request-like input.

    Metadata wins over top-level fields, which win over ``raw_body``. Within a
    source the documented key order is fixed, so aliased hints are resolved
    deterministically. Model-prefix hints and the route are used only when no
    explicit family hint exists. The input is never mutated.
    """
    sources = _sources(request)
    family_raw = _first(("task_family", "workload_class", "family"), sources)
    kind_raw = _first(("task_kind", "kind", "category"), sources)
    route = normalize_route(_first(("route", "route_type", "endpoint"), sources))
    model = _text(_first(("model",), sources))

    if family_raw:
        family = normalize_family(family_raw)
    elif kind_raw:
        family = normalize_family(kind_raw)
    elif route == "embeddings":
        family = "embedding"
    else:
        lowered = model.lower()
        family = next(
            (hint for prefix, hint in _MODEL_FAMILY_HINTS if lowered.startswith(prefix)),
            "general",
        )

    return RequestClassification(
        family=family,
        kind=normalize_kind(kind_raw) if kind_raw else "general",
        route=route,
        model_family=model_family(model),
        priority=normalize_priority(_first(("priority",), sources)),
        tools=_as_bool(_first(("tools",), sources)),
        local_only=_as_bool(_first(("local_only",), sources)),
        capabilities=normalize_capability_tokens(
            _first(("required_capabilities", "capabilities"), sources)
        ),
    )
