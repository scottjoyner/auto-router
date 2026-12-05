import time
from dataclasses import replace

import pytest

from auto_router.adaptive_capacity import ResourceObservation, resource_ceiling
from auto_router.physical_node_budget import PhysicalNodeBudget
from auto_router.providers import ProviderError


def sample(**kwargs):
    return replace(ResourceObservation(100, 8192, 8192, 4096), **kwargs)


@pytest.mark.parametrize(
    "obs,expected",
    [
        (None, 0),
        (sample(received_at=0), 0),
        (sample(received_at=102), 0),
        (sample(available_mib=1000), 0),
        (sample(available_mib=2100), 1),
        (sample(swap_free_mib=305), 0),
        (sample(swap_free_mib=1000), 1),
        (sample(swap_free_mib=9000), 0),
        (sample(swap_total_mib=0, swap_free_mib=0), 2),
        (sample(gpu_required=True, gpu_healthy=False, gpu_temp_c=44), 0),
        (sample(gpu_required=True, gpu_healthy=True, gpu_temp_c=86), 0),
        (sample(gpu_required=True, gpu_healthy=True, gpu_temp_c=80), 1),
        (sample(gpu_required=True, gpu_healthy=True, gpu_temp_c=44), 2),
        (sample(gpu_required=True, gpu_healthy=True, gpu_temp_c=None), 0),
        (sample(gpu_required=True, gpu_healthy=True, gpu_temp_c=float("nan")), 0),
        (sample(), 2),
    ],
)
def test_resource_limits(obs, expected):
    assert resource_ceiling(2, obs, now=100).limit == expected


def test_owner_zero_cannot_be_overridden():
    assert resource_ceiling(0, sample(), now=100).limit == 0


def test_owner_one_never_expands():
    assert resource_ceiling(1, sample(), now=100).limit == 1


def test_dynamic_reduction_preserves_existing_leases_and_denies_new():
    budget = PhysicalNodeBudget({"lenovo": 2, "beelink": 0}, adaptive=True)
    with pytest.raises(ProviderError):
        budget.acquire("lenovo")
    now = time.monotonic()
    budget.observe("lenovo", sample(received_at=now - 2))
    a = budget.acquire("lenovo")
    b = budget.acquire("lenovo")
    budget.observe("lenovo", sample(received_at=now - 1, available_mib=2048))
    assert budget.snapshot()["lenovo"]["effective_limit"] == 1
    assert budget.snapshot()["lenovo"]["active"] == 2
    with pytest.raises(ProviderError):
        budget.acquire("lenovo")
    budget.release(a)
    with pytest.raises(ProviderError):
        budget.acquire("lenovo")
    budget.release(b)
    budget.release(budget.acquire("lenovo"))
    budget.observe("beelink", sample(received_at=now))
    with pytest.raises(ProviderError):
        budget.acquire("beelink")


def test_out_of_order_and_unknown_observations_rejected():
    budget = PhysicalNodeBudget({"lenovo": 2}, adaptive=True)
    now = time.monotonic()
    budget.observe("lenovo", sample(received_at=now))
    with pytest.raises(ValueError):
        budget.observe("lenovo", sample(received_at=now - 1))
    with pytest.raises(ValueError):
        budget.observe("unknown", sample())
