"""Pure validation of declarative agent-worker configuration records.

The router builds local worker adapters from ``agent_workers.yaml``. This
module checks raw manifest data (plain mappings/lists) for problems that would
otherwise surface late as a broken adapter: missing identity or command,
duplicate names, unsupported launchers, out-of-range priorities and malformed
env/toolset/policy/quota fields.

It is deliberately inert: no file reads, no environment reads, no clock, no
provider calls, no routing decision and no mutation of the input. Errors are
returned as a sorted, de-duplicated list of stable strings; field errors carry
the record index but are otherwise independent of dict insertion order. An empty
list means the
configuration is acceptable.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_KNOWN_LAUNCHERS = frozenset({"stdin", "hermes_oneshot"})
_KNOWN_PRIORITIES = frozenset(
    {
        "critical",
        "repo_critical",
        "interactive",
        "batch",
        "background",
        "local_only",
    }
)
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})
_SCALAR_TYPES = (str, int, float, bool)


def _is_enabled(record: Mapping[str, Any]) -> bool:
    """Honor an explicit enabled flag; default to enabled.

    Unrecognized values default to enabled so a typo cannot silently disable a
    worker and hide its configuration errors.
    """
    if "enabled" not in record:
        return True
    value = record["enabled"]
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    token = str(value).strip().lower()
    if token in _FALSE_VALUES:
        return False
    if token in _TRUE_VALUES:
        return True
    return True


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _name_key(value: Any) -> str:
    return _text(value).lower()


def _records(raw: Any) -> tuple[list[Any] | None, list[str]]:
    """Normalize the accepted top-level shapes into a list of raw records."""
    if raw is None:
        return None, [
            "agent_workers config must be a mapping with an 'agent_workers' "
            "list or a list of records"
        ]
    if isinstance(raw, Mapping):
        if "agent_workers" in raw:
            records = raw["agent_workers"]
        elif any(key in raw for key in ("name", "type", "command")):
            records = [raw]
        else:
            return None, ["agent_workers config must contain an 'agent_workers' list"]
        if not isinstance(records, (list, tuple)):
            return None, ["agent_workers field 'agent_workers' must be a list"]
        return list(records), []
    if isinstance(raw, (list, tuple)):
        return list(raw), []
    return None, ["agent_workers config must be a mapping or a list of records"]


def _validate_string_list(label: str, value: Any, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, (list, tuple, set, frozenset)):
        errors.append(f"{label} must be a list of non-empty strings")
        return
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{label}[{index}] must be a non-empty string")


def _validate_policy(label: str, value: Any, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, Mapping):
        errors.append(f"{label} must be an object")
        return
    allowed = value.get("allowed_priorities")
    if allowed is not None:
        if not isinstance(allowed, (list, tuple, set, frozenset)):
            errors.append(f"{label}.allowed_priorities must be a list")
        else:
            for index, item in enumerate(allowed):
                token = _text(item).lower()
                if token not in _KNOWN_PRIORITIES:
                    errors.append(
                        f"{label}.allowed_priorities[{index}] is not a known priority: '{token}'"
                    )
    _validate_string_list(f"{label}.capabilities", value.get("capabilities"), errors)
    for key in ("allow_write_default", "allow_commit_default"):
        if key in value and not isinstance(value[key], bool):
            errors.append(f"{label}.{key} must be a boolean")


def _validate_quota(label: str, value: Any, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, Mapping):
        errors.append(f"{label} must be an object")
        return
    for key in ("dimension", "mode"):
        if key in value and (not isinstance(value[key], str) or not value[key].strip()):
            errors.append(f"{label}.{key} must be a non-empty string")


def _validate_env(label: str, value: Any, errors: list[str]) -> None:
    if value is None:
        return
    if not isinstance(value, Mapping):
        errors.append(f"{label} must be an object")
        return
    for key, item in value.items():
        if not _text(key):
            errors.append(f"{label} has an empty variable name")
        elif not isinstance(item, _SCALAR_TYPES) and item is not None:
            errors.append(f"{label}.{key} must be a scalar value")


def validate_agent_worker_config(raw: Any) -> list[str]:
    """Return sorted validation errors for a declarative worker config.

    ``raw`` may be a mapping containing ``agent_workers``, a single worker
    record, or a bare list of records. Disabled records are skipped (only their
    container type is checked). Invalid/missing fields each contribute a stable
    error message; never raise on malformed input.
    """
    records, errors = _records(raw)
    if records is None:
        return sorted(set(errors))

    seen: dict[str, int] = {}
    for index, record in enumerate(records):
        label = f"agent_workers[{index}]"
        if not isinstance(record, Mapping):
            errors.append(f"{label} must be an object")
            continue
        if not _is_enabled(record):
            continue

        name = _text(record.get("name"))
        if not name:
            errors.append(f"{label}: 'name' is required")
        else:
            key = _name_key(name)
            seen[key] = seen.get(key, 0) + 1

        if not _text(record.get("type")):
            errors.append(f"{label}: 'type' is required")
        if not _text(record.get("command")):
            errors.append(f"{label}: 'command' is required")

        launcher = record.get("launcher")
        if launcher is not None and _text(launcher).lower() not in _KNOWN_LAUNCHERS:
            errors.append(f"{label}.launcher is unsupported: '{_text(launcher)}'")

        priority = record.get("priority")
        if priority is not None:
            if isinstance(priority, bool) or not isinstance(priority, int) or priority < 0:
                errors.append(f"{label}.priority must be a non-negative integer")

        _validate_env(f"{label}.env", record.get("env"), errors)
        _validate_string_list(f"{label}.toolsets", record.get("toolsets"), errors)
        _validate_string_list(f"{label}.skills", record.get("skills"), errors)
        _validate_quota(f"{label}.quota", record.get("quota"), errors)
        _validate_policy(f"{label}.policy", record.get("policy"), errors)

    for name, count in seen.items():
        if count > 1:
            errors.append(f"agent_workers: duplicate worker name '{name}'")

    return sorted(set(errors))
