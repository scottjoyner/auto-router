"""Pure, deterministic model capability matching.

``PolicyEngine._model_matches`` reduces capability eligibility to
``required.issubset(model.capabilities)`` while
``live_model_routes._infer_capabilities`` guesses a capability set for models
discovered at runtime that have no static configuration. This module exposes
that matching/normalization/inference as immutable, side-effect-free data so
offline tooling, dashboards and tests can explain capability eligibility without
constructing a ``PolicyEngine``, reading settings, probing an endpoint or
consulting provider health.

It is advisory only: nothing here authorizes or changes a route, performs I/O,
or mutates the models it is given. All ordering is independent of input order.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

# Friendly aliases for the free-form capability vocabulary used across provider
# manifests and request metadata. Tokens are canonicalized (lower-case,
# underscore-separated) before lookup; unknown tokens are kept verbatim.
_CAPABILITY_ALIASES: dict[str, str] = {
    "embedding": "embed",
    "embeddings": "embed",
    "text_embedding": "embed",
    "image": "vision",
    "image_input": "vision",
    "multimodal": "vision",
    "completions": "completion",
    "text_completion": "completion",
    "tool_call": "tool_use",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "function_calling": "tool_use",
    "functions": "tool_use",
    "stream": "streaming",
    "long_context": "large_context",
    "json_mode": "json",
    "structured_output": "json",
}

_SEPARATORS = re.compile(r"[\s\-_]+")
_COMMA_OR_SPACE = re.compile(r"[,\s]+")


def _canonical_token(value: Any) -> str:
    token = _SEPARATORS.sub("_", str(value).strip().lower()).strip("_")
    return _CAPABILITY_ALIASES.get(token, token)


def normalize_capabilities(value: Any) -> frozenset[str]:
    """Return a canonical, de-duplicated capability set.

    Accepts a comma/whitespace separated string, an iterable of values, or a
    mapping (whose truthy keys, or the value of its ``capabilities`` key, are
    used). Missing and unsupported values coerce to an empty set, never raise.
    """
    if value is None:
        return frozenset()
    if isinstance(value, str):
        parts: Iterable[Any] = _COMMA_OR_SPACE.split(value.strip())
    elif isinstance(value, Mapping):
        if "capabilities" in value or "caps" in value:
            return normalize_capabilities(value.get("capabilities", value.get("caps")))
        parts = [key for key, flag in value.items() if flag]
    elif isinstance(value, (list, tuple, set, frozenset)):
        parts = value
    else:
        return frozenset()
    return frozenset(token for part in parts if (token := _canonical_token(part)))


def declared_capabilities(model: Any) -> frozenset[str]:
    """Read a model's explicitly declared capabilities without inferring any."""
    if isinstance(model, Mapping):
        raw = model.get("capabilities") or model.get("caps")
    else:
        raw = getattr(model, "capabilities", None)
    return normalize_capabilities(raw)


def model_id_of(model: Any) -> str:
    """Best-effort model identifier from a pydantic model, mapping or string."""
    if isinstance(model, str):
        return model.strip()
    if isinstance(model, Mapping):
        for key in ("alias", "provider_model", "id", "model", "name"):
            if model.get(key):
                return str(model[key]).strip()
        return ""
    for attr in ("alias", "provider_model", "id", "name"):
        value = getattr(model, attr, None)
        if value:
            return str(value).strip()
    return ""


def infer_capabilities(model_id: Any, metadata: Any = None) -> frozenset[str]:
    """Infer a minimal capability set from a model id and optional metadata.

    Mirrors ``live_model_routes._infer_capabilities`` for models that have no
    declared capabilities. A blank id yields no capabilities rather than an
    unjustified ``chat``/``completion`` claim.
    """
    mid = model_id_of(model_id).lower()
    if not mid:
        return frozenset()
    meta = metadata if isinstance(metadata, Mapping) else {}
    mtype = str(meta.get("type") or "").lower()
    if "embed" in mid or mtype in {"embedding", "embeddings"}:
        return frozenset({"embed"})
    arch = str(meta.get("architecture") or "").lower()
    if "vision" in mid or "vl" in mid or "vision" in arch:
        return frozenset({"vision", "chat", "completion"})
    return frozenset({"chat", "completion"})


def model_capabilities(model: Any, *, infer: bool = True) -> frozenset[str]:
    """Canonical capabilities for a model.

    Declared capabilities are authoritative; id-based inference is only a
    fallback for models that declare none (matching the router's live-model
    sync behavior).
    """
    declared = declared_capabilities(model)
    if declared or not infer:
        return declared
    meta: Any = (
        model.get("metadata") if isinstance(model, Mapping) else getattr(model, "metadata", None)
    )
    return infer_capabilities(model_id_of(model), meta)


def missing_capabilities(required: Any, available: Any) -> frozenset[str]:
    """Return the required capabilities absent from ``available``."""
    return normalize_capabilities(required) - normalize_capabilities(available)


def capability_coverage(required: Any, available: Any) -> float:
    """Fraction of required capabilities present (1.0 when none are required)."""
    wanted = normalize_capabilities(required)
    if not wanted:
        return 1.0
    return round(len(wanted & normalize_capabilities(available)) / len(wanted), 6)


@dataclass(frozen=True)
class CapabilityMatch:
    """Immutable explanation of how one model matches a capability requirement."""

    model_id: str
    matched: frozenset[str]
    missing: frozenset[str]
    coverage: float

    @property
    def satisfied(self) -> bool:
        return not self.missing


def evaluate_capability_match(model: Any, required: Any, *, infer: bool = True) -> CapabilityMatch:
    """Explain one model's capability match without touching router state."""
    wanted = normalize_capabilities(required)
    caps = model_capabilities(model, infer=infer)
    return CapabilityMatch(
        model_id=model_id_of(model),
        matched=frozenset(wanted & caps),
        missing=frozenset(wanted - caps),
        coverage=capability_coverage(wanted, caps),
    )


def rank_capability_matches(
    models: Iterable[Any],
    required: Any,
    *,
    infer: bool = True,
) -> list[CapabilityMatch]:
    """Rank models by fewest missing capabilities, then by model id.

    Ties are broken deterministically so the result never depends on input
    order. Models are never modified.
    """
    matches = [evaluate_capability_match(model, required, infer=infer) for model in models]
    matches.sort(key=lambda match: (len(match.missing), -len(match.matched), match.model_id))
    return matches


def best_capability_match(
    models: Iterable[Any],
    required: Any,
    *,
    infer: bool = True,
    require_all: bool = True,
) -> CapabilityMatch | None:
    """Return the best match, or ``None`` if no model qualifies.

    With ``require_all=True`` (the default) only a fully satisfying model wins;
    otherwise the closest partial match is returned.
    """
    ranked = rank_capability_matches(models, required, infer=infer)
    if not ranked:
        return None
    winner = ranked[0]
    if require_all and not winner.satisfied:
        return None
    return winner


def filter_capable_models(
    models: Iterable[Any],
    required: Any,
    *,
    infer: bool = True,
) -> list[Any]:
    """Return only models satisfying every required capability, in input order."""
    return [
        model
        for model in models
        if evaluate_capability_match(model, required, infer=infer).satisfied
    ]
