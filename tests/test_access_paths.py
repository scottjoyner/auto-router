from types import SimpleNamespace

import pytest

from auto_router import access_paths
from auto_router.access_paths import RuntimeAccessPathSelector, classify_access_transport
from auto_router.models import ModelConfig, ProviderCandidate, ProviderConfig
from auto_router.providers import ProviderError


def _candidate() -> ProviderCandidate:
    provider = ProviderConfig(
        name="runtime-xwing",
        type="lmstudio",
        node_id="xwing",
        runtime_instance_id="lmstudio-xwing-1234",
        parallel_slots=1,
        queue_limit=2,
        queue_timeout_seconds=10,
        base_url="http://192.168.1.44:1234/v1",
        access_urls=[
            "http://192.168.1.44:1234/v1",
            "http://100.90.80.70:1234/v1",
        ],
        quota_class="local",
        models=[
            ModelConfig(
                alias="local/reconciliation-default",
                provider_model="test-model",
                capabilities={"chat"},
            )
        ],
    )
    return ProviderCandidate(provider=provider, model=provider.models[0])


@pytest.mark.asyncio
async def test_prefers_reachable_lan_path() -> None:
    candidate = _candidate()
    probes: list[str] = []

    async def probe(url: str) -> bool:
        probes.append(url)
        return True

    selector = RuntimeAccessPathSelector(
        [candidate.provider],
        probe=probe,
        cache_ttl_seconds=30,
    )

    choice = await selector.select(candidate)

    assert choice.base_url == "http://192.168.1.44:1234/v1"
    assert choice.transport == "lan"
    assert probes == ["http://192.168.1.44:1234/v1"]


@pytest.mark.asyncio
async def test_falls_back_to_tailscale_for_same_runtime() -> None:
    candidate = _candidate()
    probes: list[str] = []

    async def probe(url: str) -> bool:
        probes.append(url)
        return url.startswith("http://100.")

    selector = RuntimeAccessPathSelector(
        [candidate.provider],
        probe=probe,
        cache_ttl_seconds=30,
    )

    choice = await selector.select(candidate)

    assert choice.runtime_instance_id == "lmstudio-xwing-1234"
    assert choice.base_url == "http://100.90.80.70:1234/v1"
    assert choice.transport == "tailscale"
    assert probes == [
        "http://192.168.1.44:1234/v1",
        "http://100.90.80.70:1234/v1",
    ]


@pytest.mark.asyncio
async def test_selected_path_is_cached_without_new_discovery() -> None:
    candidate = _candidate()
    calls = 0

    async def probe(_: str) -> bool:
        nonlocal calls
        calls += 1
        return True

    selector = RuntimeAccessPathSelector(
        [candidate.provider],
        probe=probe,
        cache_ttl_seconds=30,
    )

    first = await selector.select(candidate)
    second = await selector.select(candidate)

    assert first == second
    assert calls == 1


@pytest.mark.asyncio
async def test_all_unreachable_paths_fail_closed() -> None:
    candidate = _candidate()

    async def probe(_: str) -> bool:
        return False

    selector = RuntimeAccessPathSelector([candidate.provider], probe=probe)

    with pytest.raises(ProviderError, match="no approved access path") as exc:
        await selector.select(candidate)

    assert exc.value.status_code == 503
    snapshot = selector.snapshot()[0]
    assert snapshot["selected_access_url"] is None
    assert all(value == 1 for value in snapshot["probe_failures"].values())


def test_transport_classification_distinguishes_lan_and_tailnet() -> None:
    assert classify_access_transport("http://192.168.1.44:1234/v1") == "lan"
    assert classify_access_transport("http://100.90.80.70:1234/v1") == "tailscale"
    assert classify_access_transport("http://xwing.example.ts.net:1234/v1") == "tailscale"


@pytest.mark.asyncio
async def test_expired_selection_is_reprobed_and_snapshot_marks_it_stale(monkeypatch) -> None:
    """A cached choice must be re-probed only after its TTL elapses."""
    candidate = _candidate()
    clock = [100.0]
    monkeypatch.setattr(access_paths, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    reachable = {"http://192.168.1.44:1234/v1"}
    probes: list[str] = []

    async def probe(url: str) -> bool:
        probes.append(url)
        return url in reachable

    selector = RuntimeAccessPathSelector(
        [candidate.provider], probe=probe, cache_ttl_seconds=10
    )

    first = await selector.select(candidate)
    assert first.base_url == "http://192.168.1.44:1234/v1"
    assert first.selected_at == 100.0
    assert first.expires_at == 110.0
    assert probes == ["http://192.168.1.44:1234/v1"]

    clock[0] = 105.0
    assert await selector.select(candidate) == first
    assert probes == ["http://192.168.1.44:1234/v1"]

    reachable.clear()
    reachable.add("http://100.90.80.70:1234/v1")
    clock[0] = 110.5
    second = await selector.select(candidate)
    assert second.base_url == "http://100.90.80.70:1234/v1"
    assert second.selected_at == 110.5
    assert second.expires_at == 120.5
    assert probes == [
        "http://192.168.1.44:1234/v1",
        "http://192.168.1.44:1234/v1",
        "http://100.90.80.70:1234/v1",
    ]

    clock[0] = 130.0
    snapshot = selector.snapshot()[0]
    assert snapshot["selected_access_url"] == "http://100.90.80.70:1234/v1"
    assert snapshot["selection_fresh"] is False


@pytest.mark.asyncio
async def test_selector_never_probes_urls_outside_approved_list() -> None:
    """An untrusted candidate cannot smuggle a new URL into an existing runtime."""
    candidate = _candidate()
    probes: list[str] = []

    async def probe(url: str) -> bool:
        probes.append(url)
        return url == "http://192.168.1.44:1234/v1"

    selector = RuntimeAccessPathSelector([candidate.provider], probe=probe)
    rogue_provider = candidate.provider.model_copy(
        update={
            "access_urls": ["http://192.168.1.44:1234/v1", "http://attacker.example/v1"],
            "base_url": "http://attacker.example/v1",
        }
    )
    choice = await selector.select(
        ProviderCandidate(provider=rogue_provider, model=candidate.model)
    )

    assert choice.base_url == "http://192.168.1.44:1234/v1"
    assert probes == ["http://192.168.1.44:1234/v1"]
    assert selector.snapshot()[0]["approved_access_urls"] == [
        "http://192.168.1.44:1234/v1",
        "http://100.90.80.70:1234/v1",
    ]


@pytest.mark.asyncio
async def test_approved_urls_are_normalized_and_deduplicated() -> None:
    candidate = _candidate()
    provider = candidate.provider.model_copy(
        update={
            "base_url": "http://192.168.1.44:1234/v1/",
            "access_urls": [
                "http://192.168.1.44:1234/v1/",
                "",
                "http://192.168.1.44:1234/v1",
                " http://100.90.80.70:1234/v1 ",
                "http://192.168.1.44:1234/v1//",
            ],
        }
    )

    async def probe(url: str) -> bool:
        raise AssertionError(f"unexpected probe of {url}")

    selector = RuntimeAccessPathSelector([provider], probe=probe)

    assert selector.snapshot()[0]["approved_access_urls"] == [
        "http://192.168.1.44:1234/v1",
        "http://100.90.80.70:1234/v1",
    ]


@pytest.mark.parametrize(
    ("url", "transport"),
    [
        ("http://127.0.0.1:1234/v1", "loopback"),
        ("http://[::1]:1234/v1", "loopback"),
        ("http://host.docker.internal:1234/v1", "host_gateway"),
        ("http://GATEWAY.DOCKER.INTERNAL.:1234/v1", "host_gateway"),
        ("http://xwing.lan:1234/v1", "lan"),
        ("http://xwing.local:1234/v1", "lan"),
        ("http://10.0.0.5.:1234/v1", "lan"),
        ("http://169.254.1.1:1234/v1", "lan"),
        ("http://[fe80::1]:1234/v1", "lan"),
        ("http://[fd00::1]:1234/v1", "lan"),
        ("http://100.64.0.1:1234/v1", "tailscale"),
        ("http://xwing.example.TS.NET.:1234/v1", "tailscale"),
        ("http://xwing.internal:1234/v1", "local_dns"),
        ("http://8.8.8.8:1234/v1", "unknown"),
        ("http://[2001:4860:4860::8888]:1234/v1", "unknown"),
    ],
)
def test_transport_classification_edge_hosts(url: str, transport: str) -> None:
    assert classify_access_transport(url) == transport
