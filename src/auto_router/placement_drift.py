"""Pure drift analysis for the local model-placement controller.

``model_placement`` reconciles a desired resident-model list against the live
fleet inventory. This module extracts the *decision* part of that work: it turns
plain observation records into immutable node state, normalizes desired loads,
and reports the gap between them. It is advisory only: it never reads settings,
the environment, the clock or the network, never applies a load/unload, and
never mutates the data it is given. Results are deterministic and independent
of the order of the input collections.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def normalize_endpoint(value: Any) -> str:
    """Strip whitespace, trailing slashes and a trailing ``/v1`` suffix."""
    if not isinstance(value, str):
        return ""
    endpoint = value.strip().rstrip("/")
    if endpoint.endswith("/v1"):
        endpoint = endpoint[:-3].rstrip("/")
    return endpoint


def model_identity(value: Any) -> str:
    """Return a model's canonical catalog key from a plain record."""
    if not isinstance(value, Mapping):
        return "" if value is None else str(value).strip()
    raw = value.get("raw")
    nested = raw.get("key") if isinstance(raw, Mapping) else None
    candidates = (
        value.get("id"),
        nested,
        value.get("model_key"),
        value.get("key"),
        value.get("path"),
    )
    for candidate in candidates:
        if candidate is not None and str(candidate).strip():
            return str(candidate).strip()
    return ""


def is_loaded(value: Any) -> bool:
    """A model is resident when it reports loaded instances (or a loaded flag)."""
    if not isinstance(value, Mapping):
        return False
    raw = value.get("raw")
    instances = (raw.get("loaded_instances") if isinstance(raw, Mapping) else None) or value.get(
        "loaded_instances"
    )
    if isinstance(instances, (list, tuple, set)) and instances:
        return True
    flag = value.get("loaded")
    if isinstance(flag, bool):
        return flag
    if isinstance(flag, (int, float)):
        return flag != 0
    return str(flag).strip().lower() in _TRUE_VALUES if flag is not None else False


@dataclass(frozen=True)
class NodeState:
    """What a single provider node reports about resident and known models."""

    provider: str
    endpoint: str
    loaded: frozenset[str]
    available: frozenset[str]
    reachable: bool


@dataclass(frozen=True)
class DesiredPlacement:
    """A model that should be resident on a node."""

    provider: str
    model_key: str
    context_length: int
    usecase: str
    priority: int = 50


@dataclass(frozen=True)
class Drift:
    """One desired placement that is not yet satisfied."""

    provider: str
    model_key: str
    usecase: str
    priority: int
    reason: str
    swappable: bool

    @property
    def key(self) -> str:
        return f"{self.provider}|{self.model_key}"


@dataclass(frozen=True)
class DriftPlan:
    """Deterministic, immutable reconciliation plan."""

    loads: tuple[Drift, ...]
    skips: tuple[Drift, ...]
    satisfied: frozenset[str]

    @property
    def load_keys(self) -> tuple[str, ...]:
        return tuple(item.key for item in self.loads)

    @property
    def skip_keys(self) -> tuple[str, ...]:
        return tuple(item.key for item in self.skips)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return _text(value).lower() in _TRUE_VALUES


def observe_nodes(raw: Any) -> dict[str, NodeState]:
    """Normalize raw live-inventory records keyed by provider name.

    Accepts a mapping of ``provider -> record`` or an iterable of records with a
    ``name``/``provider`` field. Each record may carry ``models`` (inventory
    entries), explicit ``loaded``/``available`` key lists, an ``endpoint`` (or
    ``base_url``) and an ``ok``/``reachable`` flag. Invalid entries are ignored.
    """
    records: list[tuple[str, Any]] = []
    if isinstance(raw, Mapping):
        records = [(_text(name), record) for name, record in raw.items() if _text(name)]
    elif isinstance(raw, Iterable) and not isinstance(raw, (str, bytes)):
        for record in raw:
            if isinstance(record, NodeState):
                records.append((record.provider, record))
            elif isinstance(record, Mapping):
                name = _text(record.get("provider") or record.get("name"))
                if name:
                    records.append((name, record))
    observed: dict[str, NodeState] = {}
    for name, record in records:
        if isinstance(record, NodeState):
            observed[name] = NodeState(
                provider=name,
                endpoint=record.endpoint,
                loaded=record.loaded,
                available=record.available,
                reachable=record.reachable,
            )
            continue
        if not isinstance(record, Mapping):
            record = {}
        models = record.get("models") or []
        entries = models if isinstance(models, (list, tuple)) else []
        endpoint = normalize_endpoint(record.get("endpoint") or record.get("base_url"))
        if not endpoint:
            for entry in entries:
                if isinstance(entry, Mapping) and normalize_endpoint(entry.get("endpoint")):
                    endpoint = normalize_endpoint(entry.get("endpoint"))
                    break
        loaded = {
            key
            for key in (
                model_identity(entry)
                for entry in entries
                if isinstance(entry, Mapping) and is_loaded(entry)
            )
            if key
        }
        available = {
            key
            for key in (
                model_identity(entry) for entry in entries if isinstance(entry, Mapping)
            )
            if key
        }
        for field in ("loaded", "available"):
            values = record.get(field) or []
            keys = values if isinstance(values, (list, tuple, set, frozenset)) else []
            normalized = {key for key in (model_identity(value) for value in keys) if key}
            if field == "loaded":
                loaded |= normalized
            available |= normalized
        ok = record.get("ok", record.get("reachable", True))
        observed[name] = NodeState(
            provider=name,
            endpoint=endpoint,
            loaded=frozenset(loaded),
            available=frozenset(available),
            reachable=_truthy(ok),
        )
    return observed


def normalize_desired(raw: Any) -> tuple[DesiredPlacement, ...]:
    """Normalize desired-load records, dropping invalid and duplicate entries."""
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return ()
    seen: set[tuple[str, str]] = set()
    desired: list[DesiredPlacement] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            continue
        provider = _text(entry.get("provider"))
        model_key = model_identity(entry.get("model_key", entry.get("model")))
        if not provider or not model_key:
            continue
        key = (provider, model_key)
        if key in seen:
            continue
        seen.add(key)
        desired.append(
            DesiredPlacement(
                provider=provider,
                model_key=model_key,
                context_length=max(0, _int(entry.get("context_length"), 0)),
                usecase=_text(entry.get("usecase")) or "general",
                priority=_int(entry.get("priority"), 50),
            )
        )
    return tuple(desired)


def swappable_providers(
    profiles: Any = None, overrides: Iterable[Any] = ()
) -> frozenset[str]:
    """Nodes that may be dynamically swapped, from profiles and explicit overrides."""
    result: set[str] = set()
    if isinstance(profiles, Mapping):
        for name, profile in profiles.items():
            if isinstance(profile, Mapping) and _truthy(
                profile.get("autoload", profile.get("swappable", False))
            ):
                result.add(_text(name))
    for value in overrides or ():
        if isinstance(value, str):
            for token in value.split(","):
                if _text(token):
                    result.add(_text(token))
        elif _text(value):
            result.add(_text(value))
    result.discard("")
    return frozenset(result)


def plan_drift(
    desired: Any,
    observed: Any,
    *,
    swappable: Iterable[Any] = (),
    profiles: Any = None,
) -> DriftPlan:
    """Compare desired placements to observed nodes without side effects.

    Entries whose model key is absent from a reachable node's catalog are
    reported as ``skips`` (a doomed load), never as loads. Loads are ordered by
    descending priority, then provider and model key, so input order cannot
    change the plan.
    """
    loads: list[Drift] = []
    skips: list[Drift] = []
    satisfied: set[str] = set()
    swappable_set = swappable_providers(profiles, swappable)
    by_provider = observe_nodes(observed)
    for item in normalize_desired(desired):
        node = by_provider.get(item.provider)
        common = {
            "provider": item.provider,
            "model_key": item.model_key,
            "usecase": item.usecase,
            "priority": item.priority,
            "swappable": item.provider in swappable_set,
        }
        if node is None:
            loads.append(Drift(**common, reason="missing_node"))
            continue
        if not node.reachable:
            loads.append(Drift(**common, reason="unreachable"))
            continue
        if item.model_key in node.loaded:
            satisfied.add(f"{item.provider}|{item.model_key}")
            continue
        if node.available and item.model_key not in node.available:
            skips.append(Drift(**common, reason="absent_from_catalog"))
            continue
        loads.append(Drift(**common, reason="not_loaded"))
    def order(item: Drift) -> tuple[int, str, str, str]:
        return (-item.priority, item.provider, item.model_key, item.reason)

    return DriftPlan(
        loads=tuple(sorted(loads, key=order)),
        skips=tuple(sorted(skips, key=order)),
        satisfied=frozenset(satisfied),
    )
