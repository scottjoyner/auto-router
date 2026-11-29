"""Pure, deterministic parsing of a declarative service catalog.

The router's service inventory can be described by static YAML/JSON manifests
in addition to live probing (``service_scanner``) and the graph-backed context
projection (``config._graph_service_context``). This module turns those raw
manifest records into canonical :class:`ContextService` entries with stable
identifiers, normalized fields, deterministic de-duplication and a stable
priority ordering.

It is deliberately inert: it performs no I/O, reads no settings, makes no
routing/privacy/quota decisions, never probes a URL and never mutates the
records it is given. All ordering is independent of dict insertion order.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from auto_router.context import ContextService, ServiceStatus

DEFAULT_SERVICE_PRIORITY = 100
DEFAULT_SERVICE_TYPE = "service"

_SEPARATORS = re.compile(r"[\s_-]+")
_STATUS_VALUES = frozenset(ServiceStatus._value2member_map_)

# Friendly aliases for the free-form ``service_type`` field. Unknown values are
# kept verbatim (lower-cased) rather than discarded.
_SERVICE_TYPE_ALIASES: dict[str, str] = {
    "probe": "health",
    "healthcheck": "health",
    "health-check": "health",
    "http": "api",
    "rest": "api",
    "web": "ui",
    "dashboard": "ui",
}

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def normalize_service_id(value: Any) -> str:
    """Return a stable identifier: lower-case, hyphen-separated, trimmed.

    Whitespace, underscores and hyphens collapse to a single hyphen and leading
    or trailing separators are dropped. Non-string and missing inputs coerce to
    an empty string (never raise).
    """
    text = "" if value is None else str(value)
    return _SEPARATORS.sub("-", text.strip().lower()).strip("-")


def parse_tags(value: Any) -> set[str]:
    """Parse a tag field into a de-duplicated set of stripped strings.

    Accepts a list/tuple/set, a comma-separated string, or ``None``. Non-string
    elements are coerced with ``str()`` so malformed catalog data cannot raise.
    """
    if value is None:
        return set()
    if isinstance(value, str):
        parts: list[Any] = value.split(",")
    elif isinstance(value, (list, tuple, set, frozenset)):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.extend(item.split(","))
            else:
                parts.append(item)
    else:
        return set()
    return {tag for part in parts if (tag := str(part).strip())}


def _first_present(raw: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    """Return the first non-empty value among ``keys`` (blank strings skipped)."""
    for key in keys:
        value = raw.get(key)
        if value is not None and (not isinstance(value, str) or value.strip()):
            return value
    return default


def _is_enabled(raw: Mapping[str, Any]) -> bool:
    """Honor an explicit ``enabled``/``disabled`` flag; default to enabled.

    An unrecognized flag value is treated as enabled so a typo cannot silently
    drop a service from the catalog.
    """
    for key, inverted in (("enabled", False), ("disabled", True)):
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, bool):
            result = value
        elif isinstance(value, (int, float)):
            result = value != 0
        else:
            token = str(value).strip().lower()
            if token in _TRUE_VALUES:
                result = True
            elif token in _FALSE_VALUES:
                result = False
            else:
                result = True
        return not result if inverted else result
    return True


def _parse_priority(value: Any, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_service_record(
    raw: Any,
    *,
    default_priority: int = DEFAULT_SERVICE_PRIORITY,
) -> ContextService | None:
    """Parse one raw catalog record, or return ``None`` if it is unusable.

    Records without a usable identifier and records explicitly disabled are
    skipped. Several common field aliases are accepted (``id``/``service_id``,
    ``type``/``service_type``, ``endpoint``/``url``) so heterogeneous manifests
    normalize to one shape.
    """
    if not isinstance(raw, Mapping) or not _is_enabled(raw):
        return None

    service_id = normalize_service_id(_first_present(raw, "service_id", "id", "name"))
    if not service_id:
        return None

    status_raw = str(_first_present(raw, "status", "state", default="unknown")).strip().lower()
    status = ServiceStatus(status_raw) if status_raw in _STATUS_VALUES else ServiceStatus.unknown

    service_type = str(
        _first_present(raw, "service_type", "type", "kind", default=DEFAULT_SERVICE_TYPE)
    ).strip().lower()
    service_type = service_type or DEFAULT_SERVICE_TYPE
    service_type = _SERVICE_TYPE_ALIASES.get(service_type, service_type)

    health_url_raw = _first_present(raw, "health_url", "probe_url")
    health_url = str(health_url_raw).strip() if health_url_raw is not None else None
    url = str(_first_present(raw, "url", "endpoint", "address", default="")).strip()
    if not url and health_url:
        url = health_url

    node_id_raw = _first_present(raw, "node_id", "node", "host")
    provider_raw = _first_present(raw, "provider", "provider_id", "owner")

    return ContextService(
        service_id=service_id,
        name=str(_first_present(raw, "name", "display_name", default=service_id)).strip(),
        url=url,
        service_type=service_type,
        node_id=str(node_id_raw).strip() if node_id_raw is not None else None,
        provider=str(provider_raw).strip() if provider_raw is not None else None,
        status=status,
        health_url=health_url,
        tags=parse_tags(raw.get("tags")),
        detail=str(_first_present(raw, "detail", "description", default="")).strip(),
        priority=_parse_priority(_first_present(raw, "priority", "rank"), default_priority),
    )


def parse_service_catalog(
    records: Iterable[Any] | Mapping[str, Any] | None,
    *,
    default_priority: int = DEFAULT_SERVICE_PRIORITY,
) -> list[ContextService]:
    """Parse a catalog of records into a stable, de-duplicated list.

    A single mapping is accepted as a one-item catalog. Invalid, disabled and
    identifier-less records are skipped. When several records share an id the
    **last** one wins, but the entry keeps the position of the first occurrence
    so overriding a field never reshuffles unrelated entries. The final list is
    sorted by ``(priority, service_id)`` for full order independence.
    """
    if records is None:
        return []
    if isinstance(records, Mapping):
        iterable: list[Any] = [records]
    else:
        try:
            iterable = list(records)
        except TypeError:
            return []

    positions: dict[str, tuple[int, ContextService]] = {}
    for index, raw in enumerate(iterable):
        parsed = parse_service_record(raw, default_priority=default_priority)
        if parsed is None:
            continue
        key = normalize_service_id(parsed.service_id)
        if key in positions:
            first_index = positions[key][0]
            positions[key] = (first_index, parsed)
        else:
            positions[key] = (index, parsed)

    services = [entry for _, entry in sorted(positions.values(), key=lambda item: item[0])]
    services.sort(key=lambda service: (service.priority, service.service_id))
    return services


def service_catalog_index(services: Iterable[ContextService]) -> dict[str, ContextService]:
    """Index services by normalized id; later entries win on collision."""
    return {normalize_service_id(service.service_id): service for service in services}


def merge_service_catalogs(*groups: Iterable[ContextService] | None) -> list[ContextService]:
    """Merge already-parsed catalogs, with later groups overriding earlier ones.

    Like :func:`parse_service_catalog`, each id keeps its first-seen position
    while its value is replaced by the latest occurrence, and the result is
    ordered by ``(priority, service_id)``.
    """
    positions: dict[str, tuple[int, ContextService]] = {}
    position = 0
    for group in groups:
        for service in group or []:
            if not isinstance(service, ContextService):
                continue
            key = normalize_service_id(service.service_id)
            if key in positions:
                first_index = positions[key][0]
                positions[key] = (first_index, service)
            else:
                positions[key] = (position, service)
            position += 1

    services = [entry for _, entry in sorted(positions.values(), key=lambda item: item[0])]
    services.sort(key=lambda service: (service.priority, service.service_id))
    return services
