"""Consume an operator-controlled, atomically published local telemetry snapshot.

File access control is the trust boundary. Never accept observations from an
inference request or unsigned network feed. This is a single-process consumer.
"""
from __future__ import annotations
import asyncio
import json
import math
import time
from pathlib import Path

from auto_router.adaptive_capacity import ResourceObservation
from auto_router.physical_node_budget import PhysicalNodeBudget


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate telemetry key")
        result[key] = value
    return result


class SnapshotConsumer:
    def __init__(self, budget: PhysicalNodeBudget):
        self.budget = budget
        self.last_timestamp = -1.0

    def accept(self, text: str, *, wall: float | None = None,
               monotonic: float | None = None) -> bool:
        wall = time.time() if wall is None else wall
        monotonic = time.monotonic() if monotonic is None else monotonic
        try:
            doc = json.loads(text, object_pairs_hook=unique_pairs)
            if not isinstance(doc, dict) or set(doc) != {"schema_version", "sampled_at", "nodes"}:
                raise ValueError("invalid snapshot")
            if doc["schema_version"] != "1" or not isinstance(doc["nodes"], dict):
                raise ValueError("invalid schema")
            ts = doc["sampled_at"]
            if type(ts) not in (int, float) or not math.isfinite(ts) or not 0 <= wall-ts <= 90:
                raise ValueError("stale or future snapshot")
            if ts <= self.last_timestamp:
                # Never refresh a replayed observation. Older snapshots fail closed.
                if ts < self.last_timestamp:
                    self.budget.clear_observations()
                return False
            values = {}
            for node, row in doc["nodes"].items():
                if node not in self.budget.limits or not isinstance(row, dict):
                    continue
                if set(row) != {"available_mib","swap_total_mib","swap_free_mib",
                                "gpu_required","gpu_healthy","gpu_temp_c"}:
                    continue
                if any(type(row[k]) is not int or row[k]<0 for k in
                       ("available_mib","swap_total_mib","swap_free_mib")):
                    continue
                if type(row["gpu_required"]) is not bool:
                    continue
                if row["gpu_healthy"] is not None and type(row["gpu_healthy"]) is not bool:
                    continue
                temp = row["gpu_temp_c"]
                if temp is not None and (type(temp) not in (float,int) or not math.isfinite(temp)):
                    continue
                values[node] = ResourceObservation(received_at=monotonic-(wall-ts), **row)
            self.budget.replace_observations(values)
            self.last_timestamp = ts
            return True
        except (ValueError, TypeError, KeyError, OverflowError):
            self.budget.clear_observations()
            return False


async def telemetry_poll(budget: PhysicalNodeBudget, path: str, interval: float = 5.0) -> None:
    consumer = SnapshotConsumer(budget)
    while True:
        try:
            # The file is a small operator-controlled snapshot, not a public upload.
            text = await asyncio.to_thread(Path(path).read_text, encoding="utf-8")
            if len(text) > 65536:
                raise ValueError("oversized snapshot")
            consumer.accept(text)
        except (OSError, UnicodeError, ValueError):
            budget.clear_observations()
        await asyncio.sleep(interval)
