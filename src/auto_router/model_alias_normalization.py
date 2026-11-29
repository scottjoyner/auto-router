"""Pure normalization and indexing of model alias identifiers.

The router accepts model identifiers in several spellings: bare aliases,
provider-scoped ids (``provider.model``), namespaced pseudo-models
(``auto/summary``) and aliases that differ only by case, whitespace or a
trailing slash. This module canonicalizes those spellings into stable lookup
keys and builds a deterministic alias index from plain model records.

It is deliberately inert: no settings, files, environment, clock, providers,
network or routing decisions, and no mutation of the input. Resolution returns
the original record so callers keep authoritative casing. Distinct from the
context-snapshot alias layer, this module operates on raw mappings and is
usable before any snapshot is built.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

_WS = re.compile(r"\s+")
_ALIAS_FIELDS = ("model_id", "alias", "name", "provider_model")
_LIST_TYPES = (list, tuple, set, frozenset)


def canonical_alias(value: Any) -> str:
    """Return a canonical lookup key for a model alias.

    Non-scalar containers and ``None`` map to the empty string. Scalars are
    stripped, lowercased, have internal whitespace runs collapsed to a single
    space and lose trailing slashes, while ``/`` and ``.`` namespaces are kept
    intact so distinct models are not conflated.
    """
    if value is None or isinstance(value, _LIST_TYPES + (dict,)):
        return ""
    text = _WS.sub(" ", str(value).strip().lower())
    return text.rstrip("/")


def normalize_alias_list(values: Any) -> tuple[str, ...]:
    """Canonicalize an alias sequence, dropping empties and duplicates.

    First occurrence wins so the result is stable regardless of caller casing.
    Non-sequences yield an empty tuple.
    """
    if not isinstance(values, _LIST_TYPES):
        return ()
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = canonical_alias(value)
        if key and key not in seen:
            seen.add(key)
            result.append(key)
    return tuple(result)


def alias_keys(record: Mapping[str, Any]) -> frozenset[str]:
    """Collect every canonical lookup key a model record answers to.

    Beside the direct identity fields, a provider-scoped ``provider.key`` form
    is added for each unscoped alias. The input is never mutated.
    """
    keys: set[str] = set()
    provider = canonical_alias(record.get("provider"))

    def add(value: Any) -> None:
        key = canonical_alias(value)
        if not key:
            return
        keys.add(key)
        if provider and not key.startswith(f"{provider}."):
            keys.add(f"{provider}.{key}")

    for field in _ALIAS_FIELDS:
        add(record.get(field))
    for value in record.get("aliases") or ():
        add(value)
    return frozenset(keys)


def build_alias_index(
    records: Iterable[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """Map canonical alias keys to their model record.

    Iteration order is stable and the first record that claims a key wins, so a
    later duplicate cannot silently displace an earlier registration. Invalid
    entries are skipped rather than raising.
    """
    index: dict[str, Mapping[str, Any]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        for key in alias_keys(record):
            index.setdefault(key, record)
    return index


def resolve_model_alias(
    index: Mapping[str, Mapping[str, Any]],
    requested: Any,
) -> Mapping[str, Any] | None:
    """Resolve a requested model identifier against a built index."""
    key = canonical_alias(requested)
    if not key:
        return None
    return index.get(key)
