import json
import time

import pytest

from auto_router.node_telemetry import SnapshotConsumer
from auto_router.physical_node_budget import PhysicalNodeBudget, load_physical_node_budget


def row(**kw):
    return dict(available_mib=8192,swap_total_mib=4096,swap_free_mib=2048,
                gpu_required=False,gpu_healthy=None,gpu_temp_c=None) | kw

def snapshot(ts, nodes):
    return json.dumps({"schema_version":"1","sampled_at":ts,"nodes":nodes})

def test_snapshot_replaces_missing_nodes_and_keeps_nas_excluded():
    b=PhysicalNodeBudget({"a":2,"b":1,"beelink":0},adaptive=True)
    c=SnapshotConsumer(b)
    now=time.time()
    assert c.accept(snapshot(now-1,{"a":row(),"b":row(),"beelink":row()}))
    assert b.snapshot()["a"]["effective_limit"]==2
    assert b.snapshot()["beelink"]["effective_limit"]==0
    assert c.accept(snapshot(now,{"a":row(available_mib=2048)}))
    assert b.snapshot()["a"]["effective_limit"]==1
    assert b.snapshot()["b"]["effective_limit"]==0

def test_duplicate_read_does_not_extend_observation_age():
    b=PhysicalNodeBudget({"a":1},adaptive=True);c=SnapshotConsumer(b)
    now=time.time();m=time.monotonic()
    doc=snapshot(now-30,{"a":row()})
    assert c.accept(doc,wall=now,monotonic=m)
    before=b._observations["a"].received_at
    assert not c.accept(doc,wall=now+20,monotonic=m+20)
    assert b._observations["a"].received_at==before

@pytest.mark.parametrize("delta",[-91,1])
def test_invalid_time_clears_capacity(delta):
    b=PhysicalNodeBudget({"a":1},adaptive=True);c=SnapshotConsumer(b)
    now=time.time()
    assert c.accept(snapshot(now-1,{"a":row()}))
    assert not c.accept(snapshot(now+delta,{"a":row()}),wall=now)
    assert b.snapshot()["a"]["effective_limit"]==0

def test_old_snapshot_cannot_reopen_capacity():
    b=PhysicalNodeBudget({"a":1},adaptive=True);c=SnapshotConsumer(b)
    now=time.time()
    assert c.accept(snapshot(now,{"a":row()}))
    assert not c.accept(snapshot(now-1,{"a":row()}))
    assert b.snapshot()["a"]["effective_limit"]==0
    assert not c.accept(snapshot(now,{"a":row()}))
    assert b.snapshot()["a"]["effective_limit"]==0

@pytest.mark.parametrize("bad",['not json','{"schema_version":"1","schema_version":"1"}'])
def test_malformed_snapshot_denies(bad):
    b=PhysicalNodeBudget({"a":1},adaptive=True);c=SnapshotConsumer(b)
    assert c.accept(snapshot(time.time(),{"a":row()}))
    assert not c.accept(bad)
    assert b.snapshot()["a"]["effective_limit"]==0

def test_bad_rows_and_unknown_nodes_do_not_admit():
    b=PhysicalNodeBudget({"a":1},adaptive=True);c=SnapshotConsumer(b)
    assert c.accept(snapshot(time.time(),{"a":row(available_mib=True),"unknown":row()}))
    assert b.snapshot()["a"]["effective_limit"]==0

def test_adaptive_requires_owner_policy():
    with pytest.raises(ValueError):load_physical_node_budget(None,adaptive=True)
