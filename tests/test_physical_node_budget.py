import asyncio

import pytest

from auto_router.admission import RuntimeAdmissionController
from auto_router.models import ModelConfig, ProviderCandidate, ProviderConfig
from auto_router.physical_node_budget import PhysicalNodeBudget
from auto_router.providers import ProviderError


def candidate(name, node, *, enabled=True):
    model = ModelConfig(alias=f"local/{name}", provider_model=name)
    provider = ProviderConfig(name=name, type="llama_cpp", node_id=node,
                              enabled=enabled, runtime_instance_id=name,
                              parallel_slots=2, queue_limit=0,
                              base_url="http://localhost:1234/v1", models=[model])
    return ProviderCandidate(provider=provider, model=model)


@pytest.mark.asyncio
async def test_same_node_distinct_runtimes_share_limit():
    a, b = candidate("cpu", "lenovo"), candidate("gpu", "LENOVO")
    budget = PhysicalNodeBudget({"lenovo": 1})
    c = RuntimeAdmissionController([a.provider, b.provider], node_budget=budget)
    lease = await c.acquire(a)
    with pytest.raises(ProviderError, match="physical-node capacity exhausted"):
        await c.acquire(b)
    assert sum(r["active"] for r in c.snapshot()) == 1
    await lease.release()
    async with await c.acquire(b):
        assert budget.snapshot()["lenovo"]["active"] == 1
    assert budget.snapshot()["lenovo"]["active"] == 0


@pytest.mark.asyncio
async def test_two_lanes_and_other_nodes_are_independent():
    a, b, d = candidate("cpu", "lenovo"), candidate("gpu", "lenovo"), candidate("ornith", "destroyer")
    budget = PhysicalNodeBudget({"lenovo": 2, "destroyer": 1})
    c = RuntimeAdmissionController([x.provider for x in (a,b,d)], node_budget=budget)
    leases = [await c.acquire(x) for x in (a,b,d)]
    assert budget.snapshot()["lenovo"]["active"] == 2
    with pytest.raises(ProviderError, match="physical-node capacity"):
        await c.acquire(a)
    for lease in leases: await lease.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("node",["beelink","unknown",None])
async def test_zero_or_unknown_node_denies_and_releases_runtime(node):
    a = candidate("a",node)
    budget = PhysicalNodeBudget({"beelink":0})
    c = RuntimeAdmissionController([a.provider],node_budget=budget)
    with pytest.raises(ProviderError,match="physical-node admission unavailable"):
        await c.acquire(a)
    assert c.snapshot()[0]["active"] == 0


@pytest.mark.asyncio
async def test_old_and_new_generations_share_same_budget():
    a,b=candidate("old","destroyer"),candidate("new","destroyer")
    budget=PhysicalNodeBudget({"destroyer":1})
    old=RuntimeAdmissionController([a.provider],node_budget=budget)
    new=RuntimeAdmissionController([b.provider],node_budget=budget)
    lease=await old.acquire(a)
    with pytest.raises(ProviderError,match="physical-node capacity"):
        await new.acquire(b)
    await lease.release()
    await (await new.acquire(b)).release()


@pytest.mark.asyncio
async def test_disabled_provider_never_acquires():
    a=candidate("off","lenovo",enabled=False)
    c=RuntimeAdmissionController([a.provider],node_budget=PhysicalNodeBudget({"lenovo":2}))
    with pytest.raises(ProviderError,match="no admission record"): await c.acquire(a)


@pytest.mark.asyncio
async def test_release_twice_and_exception_are_safe():
    a=candidate("a","lenovo")
    budget=PhysicalNodeBudget({"lenovo":1})
    c=RuntimeAdmissionController([a.provider],node_budget=budget)
    lease=await c.acquire(a)
    await asyncio.gather(lease.release(),lease.release())
    assert budget.snapshot()["lenovo"]["active"]==0
    with pytest.raises(ValueError):
        async with await c.acquire(a):raise ValueError("synthetic")
    assert budget.snapshot()["lenovo"]["active"]==0


@pytest.mark.parametrize("limits",[{"a":-1},{"a":True},{"":1},{"a":1,"A":2}])
def test_invalid_policy(limits):
    with pytest.raises(ValueError): PhysicalNodeBudget(limits)


@pytest.mark.asyncio
async def test_cancelled_release_retains_budget_until_runtime_cleanup():
    a,b=candidate("a","destroyer"),candidate("b","destroyer")
    budget=PhysicalNodeBudget({"destroyer":1})
    c=RuntimeAdmissionController([a.provider,b.provider],node_budget=budget)
    lease=await c.acquire(a)
    gate=c._gates["a"]
    await gate._lock.acquire()
    try:
        task=asyncio.create_task(lease.release())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):await task
        assert budget.snapshot()["destroyer"]["active"]==1
        with pytest.raises(ProviderError,match="physical-node capacity"):
            await c.acquire(b)
    finally:
        gate._lock.release()
    await lease.release()
    assert budget.snapshot()["destroyer"]["active"]==0
    assert sum(r["active"] for r in c.snapshot())==0


@pytest.mark.asyncio
async def test_dispatch_candidate_cannot_override_registered_node():
    a=candidate("a","beelink")
    budget=PhysicalNodeBudget({"beelink":0,"lenovo":2})
    c=RuntimeAdmissionController([a.provider],node_budget=budget)
    forged=a.model_copy(update={"provider":a.provider.model_copy(update={"node_id":"lenovo"})})
    with pytest.raises(ProviderError,match="physical-node admission unavailable"):
        await c.acquire(forged)


def test_operator_policy_loading(tmp_path):
    from auto_router.physical_node_budget import load_physical_node_budget
    p=tmp_path/"limits.json"
    p.write_text('{"schema_version":"1","limits":{"Beelink":0,"Destroyer":1}}')
    budget=load_physical_node_budget(str(p))
    assert budget.snapshot()=={"beelink":{"limit":0,"active":0},"destroyer":{"limit":1,"active":0}}
    assert load_physical_node_budget(None) is None


@pytest.mark.parametrize("body",[
    '{"schema_version":"1","limits":{"a":1,"a":2}}',
    '{"schema_version":"1","limits":{"a":1,"A":2}}',
    '{"schema_version":"1","limits":{"a":true}}',
    '{"schema_version":"2","limits":{"a":1}}',
    '{"schema_version":"1","limits":{},"extra":1}',
    'not json',
])
def test_malformed_explicit_policy_fails_closed(tmp_path,body):
    from auto_router.physical_node_budget import load_physical_node_budget
    p=tmp_path/"limits.json";p.write_text(body)
    with pytest.raises(ValueError):load_physical_node_budget(str(p))


def test_missing_explicit_policy_fails_closed(tmp_path):
    from auto_router.physical_node_budget import load_physical_node_budget
    with pytest.raises(FileNotFoundError):load_physical_node_budget(str(tmp_path/"absent"))
