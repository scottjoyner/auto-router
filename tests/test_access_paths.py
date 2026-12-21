import pytest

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
async def test_explicit_transport_metadata_survives_host_gateway_proxy_urls() -> None:
    lan = "http://host.docker.internal:19190/v1"
    tailscale = "http://host.docker.internal:19187/v1"
    model = ModelConfig(alias="strata/qwen4", provider_model="strata/qwen4")
    provider = ProviderConfig(
        name="strata-xwing-proxy",
        type="openai_compatible",
        node_id="xwing",
        runtime_instance_id="xwing-strata-qwen4",
        base_url=lan,
        access_urls=[lan, tailscale],
        access_path_transports={lan: "lan", tailscale: "tailscale"},
        parallel_slots=4,
        queue_limit=4,
        models=[model],
    )
    candidate = ProviderCandidate(provider=provider, model=model)
    selector = RuntimeAccessPathSelector([provider], probe=lambda _url: _true())

    choice = await selector.select(candidate)

    assert choice.base_url == lan
    assert choice.transport == "lan"


@pytest.mark.asyncio
async def test_explicit_transport_metadata_tracks_tailscale_fallback() -> None:
    lan = "http://host.docker.internal:19190/v1"
    tailscale = "http://host.docker.internal:19187/v1"
    model = ModelConfig(alias="strata/qwen4", provider_model="strata/qwen4")
    provider = ProviderConfig(
        name="strata-xwing-proxy",
        type="openai_compatible",
        node_id="xwing",
        runtime_instance_id="xwing-strata-qwen4",
        base_url=lan,
        access_urls=[lan, tailscale],
        access_path_transports={lan: "lan", tailscale: "tailscale"},
        parallel_slots=4,
        queue_limit=4,
        models=[model],
    )
    candidate = ProviderCandidate(provider=provider, model=model)

    async def probe(url: str) -> bool:
        return url == tailscale

    selector = RuntimeAccessPathSelector([provider], probe=probe)
    choice = await selector.select(candidate)

    assert choice.base_url == tailscale
    assert choice.transport == "tailscale"


async def _true() -> bool:
    return True


@pytest.mark.asyncio
async def test_probe_passes_provider_headers_and_rejects_forbidden_primary_path(
    monkeypatch,
) -> None:
    lan = "http://host.docker.internal:19185/v1"
    tailscale = "http://host.docker.internal:19187/v1"
    model = ModelConfig(alias="strata/qwen4", provider_model="strata/qwen4")
    provider = ProviderConfig(
        name="strata-r9700",
        type="openai_compatible",
        node_id="x1-370",
        runtime_instance_id="x1-strata-compact",
        base_url=lan,
        access_urls=[lan, tailscale],
        access_path_transports={lan: "lan", tailscale: "tailscale"},
        headers={"Host": "127.0.0.1"},
        parallel_slots=4,
        queue_limit=4,
        models=[model],
    )
    candidate = ProviderCandidate(provider=provider, model=model)
    observed: list[tuple[str, dict[str, str] | None]] = []

    class Response:
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code

    class FakeClient:
        def __init__(self, **_: object) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def get(self, url: str, *, headers=None):
            observed.append((url, headers))
            return Response(403 if url.startswith(lan) else 200)

    monkeypatch.setattr("auto_router.access_paths.httpx.AsyncClient", FakeClient)
    selector = RuntimeAccessPathSelector([provider])

    choice = await selector.select(candidate)

    assert choice.base_url == tailscale
    assert choice.transport == "tailscale"
    assert observed == [
        (f"{lan}/models", {"Host": "127.0.0.1"}),
        (f"{tailscale}/models", {"Host": "127.0.0.1"}),
    ]


@pytest.mark.asyncio
async def test_forbidden_all_approved_paths_fail_closed(monkeypatch) -> None:
    candidate = _candidate()

    class Response:
        status_code = 403

    class FakeClient:
        def __init__(self, **_: object) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def get(self, _url: str, *, headers=None):
            return Response()

    monkeypatch.setattr("auto_router.access_paths.httpx.AsyncClient", FakeClient)
    selector = RuntimeAccessPathSelector([candidate.provider])

    with pytest.raises(ProviderError, match="no approved access path"):
        await selector.select(candidate)

    assert all(
        value == 1
        for value in selector.snapshot()[0]["probe_failures"].values()
    )
