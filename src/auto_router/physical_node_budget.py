"""Optional shared physical-node budget, independent of model aliases.

All controllers/generations using the same budget share one in-process counter.
The caller must supply an independently authorized policy. Unknown nodes deny.
No network, configuration mutation, or cross-process authority is implied.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from auto_router.adaptive_capacity import ResourceObservation, resource_ceiling
from auto_router.providers import ProviderError


def _node_key(value: str | None) -> str:
    return (value or "").strip().casefold()


class PhysicalNodeBudget:
    def __init__(self, limits: Mapping[str, int], *, adaptive: bool = False) -> None:
        normalized: dict[str, int] = {}
        for node, limit in limits.items():
            key = _node_key(node)
            if not key or key in normalized or type(limit) is not int or limit < 0:
                raise ValueError("invalid or duplicate physical-node budget")
            normalized[key] = limit
        self.limits = MappingProxyType(normalized)
        self._active = {key: 0 for key in normalized}
        self._adaptive = adaptive
        self._observations: dict[str, ResourceObservation] = {}

    def observe(self, node: str, observation: ResourceObservation) -> None:
        """Only a trusted local collector may call this method."""
        key = _node_key(node)
        if key not in self.limits:
            raise ValueError("unknown physical node")
        previous = self._observations.get(key)
        if previous is not None and observation.received_at <= previous.received_at:
            raise ValueError("nonmonotonic physical-node observation")
        self._observations[key] = observation

    def clear_observations(self) -> None:
        self._observations.clear()

    def replace_observations(self, values: Mapping[str, ResourceObservation]) -> None:
        if not set(values).issubset(self.limits):
            raise ValueError("unknown physical node")
        self._observations = dict(values)

    def _effective(self, key: str) -> tuple[int, str]:
        cap = self.limits.get(key, 0)
        if not self._adaptive:
            return cap, "static_owner_limit"
        decision = resource_ceiling(cap, self._observations.get(key))
        return decision.limit, decision.reason

    def acquire(self, node: str | None) -> str:
        # No await: atomic within the router's single event loop.
        key = _node_key(node)
        cap, reason = self._effective(key)
        if cap <= 0:
            raise ProviderError(
                f"physical-node admission unavailable for {key or 'unknown'}: {reason}",
                status_code=503,
                retryable=True,
            )
        if self._active[key] >= cap:
            raise ProviderError(
                f"physical-node capacity exhausted for {key}",
                status_code=429,
                retryable=True,
            )
        self._active[key] += 1
        return key

    def release(self, key: str) -> None:
        if key not in self._active or self._active[key] <= 0:
            raise RuntimeError("physical-node budget release without reservation")
        self._active[key] -= 1

    def snapshot(self) -> dict[str, dict[str, int | str]]:
        result: dict[str, dict[str, int | str]] = {
            k: {"limit": cap, "active": self._active[k]} for k, cap in self.limits.items()
        }
        if self._adaptive:
            for key, item in result.items():
                item["effective_limit"], item["reason"] = self._effective(key)
        return result


def load_physical_node_budget(
    path: str | None, *, adaptive: bool = False
) -> PhysicalNodeBudget | None:
    """Read a local operator-owned ceiling; never confer projection authority."""
    if path is None:
        if adaptive:
            raise ValueError("adaptive telemetry requires an owner policy")
        return None
    if not path.strip():
        raise ValueError("physical-node budget path is empty")

    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate physical-node policy key")
            result[key] = value
        return result

    payload = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)
    if not isinstance(payload, dict) or set(payload) != {"schema_version", "limits"}:
        raise ValueError("invalid physical-node policy document")
    if payload["schema_version"] != "1" or not isinstance(payload["limits"], dict):
        raise ValueError("invalid physical-node policy version or limits")
    return PhysicalNodeBudget(payload["limits"], adaptive=adaptive)
