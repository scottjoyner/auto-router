"""Conservative, process-local resource ceilings. No telemetry grants authority."""
from __future__ import annotations

from dataclasses import dataclass
import math
import time


@dataclass(frozen=True)
class ResourceObservation:
    received_at: float
    available_mib: int
    swap_total_mib: int
    swap_free_mib: int
    gpu_required: bool = False
    gpu_healthy: bool | None = None
    gpu_temp_c: float | None = None


@dataclass(frozen=True)
class CapacityDecision:
    limit: int
    reason: str


def resource_ceiling(
    owner_limit: int,
    observation: ResourceObservation | None,
    *,
    now: float | None = None,
    ttl_seconds: float = 90.0,
) -> CapacityDecision:
    """Never exceeds the authorized limit; missing or stale evidence denies."""
    if type(owner_limit) is not int or owner_limit < 0:
        raise ValueError("invalid owner limit")
    if owner_limit == 0:
        return CapacityDecision(0, "owner_excluded")
    clock = time.monotonic() if now is None else now
    if not math.isfinite(clock) or not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
        raise ValueError("invalid observation clock or TTL")
    if observation is None:
        return CapacityDecision(0, "missing_observation")
    o = observation
    if not math.isfinite(o.received_at) or not 0 <= clock - o.received_at <= ttl_seconds:
        return CapacityDecision(0, "stale_or_future_observation")
    if any(type(v) is not int or v < 0 for v in
           (o.available_mib, o.swap_total_mib, o.swap_free_mib)):
        return CapacityDecision(0, "invalid_memory_observation")
    if o.swap_free_mib > o.swap_total_mib:
        return CapacityDecision(0, "invalid_swap_observation")
    if type(o.gpu_required) is not bool:
        return CapacityDecision(0, "invalid_gpu_requirement")
    if o.gpu_required:
        if o.gpu_healthy is not True:
            return CapacityDecision(0, "gpu_unhealthy_or_unknown")
        if (o.gpu_temp_c is None or isinstance(o.gpu_temp_c, bool)
                or not isinstance(o.gpu_temp_c, (int, float))
                or not math.isfinite(o.gpu_temp_c)
                or not 0 <= o.gpu_temp_c <= 130):
            return CapacityDecision(0, "gpu_temperature_unknown")
        if o.gpu_temp_c >= 85:
            return CapacityDecision(0, "gpu_thermal_hold")
    if o.available_mib < 1536:
        return CapacityDecision(0, "memory_hold")
    if o.swap_total_mib and (o.swap_free_mib < 512 or
                             o.swap_free_mib / o.swap_total_mib < 0.05):
        return CapacityDecision(0, "swap_hold")
    if (o.available_mib < 4096
        or (o.swap_total_mib and o.swap_free_mib / o.swap_total_mib < 0.25)
        or (o.gpu_required and o.gpu_temp_c >= 75)):
        return CapacityDecision(min(1, owner_limit), "constrained")
    return CapacityDecision(owner_limit, "within_resource_ceiling")
