from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

import auto_router.live_model_routes as routes
import auto_router.main as main_module
from auto_router.circuit_breaker import CircuitBreakerManager
from auto_router.config import ContextSnapshot, PolicyRegistry, ProviderRegistry
from auto_router.live_models import LiveModelCache
from auto_router.model_registry import ModelRegistryStore
from auto_router.models import ModelConfig, ProviderConfig
from auto_router.policy import PolicyEngine
from auto_router.providers import LMStudioProvider, _safe_endpoint
from auto_router.signal_registry import ContextSignalStore

X1_URL = "http://100.64.43.123:1234/v1"
NPU_URL = "http://100.64.43.123:52625/v1"


def _provider(
    name: str = "lmstudio-x1-370",
    *,
    provider_type: str = "lmstudio",
    node_id: str = "x1-370",
    base_url: str = X1_URL,
    quota_class: str = "local",
) -> ProviderConfig:
    return ProviderConfig(
        name=name,
        type=provider_type,
        node_id=node_id,
        enabled=True,
        base_url=base_url,
        priority=100,
        quota_class=quota_class,
        models=[
            ModelConfig(
                alias="local/quick",
                provider_model="toolcall-v5-3b",
                capabilities={"chat", "local_only"},
            )
        ],
    )


def _state(tmp_path, providers: ProviderRegistry):
    return SimpleNamespace(
        providers=providers,
        context=ContextSnapshot(),
        live_models=LiveModelCache(ttl_seconds=120),
        model_registry=ModelRegistryStore(f"sqlite:///{tmp_path / 'router.sqlite3'}"),
        signal_registry=ContextSignalStore(f"sqlite:///{tmp_path / 'signals.sqlite3'}"),
        policy_engine=SimpleNamespace(context=None),
        circuits=CircuitBreakerManager(),
    )


def _isolate_probe_state(monkeypatch) -> None:
    monkeypatch.setattr(routes, "_LIVE_OK_STATE", {})
    monkeypatch.setattr(routes, "_LIVE_SIG_STATE", {})
    monkeypatch.setattr(routes, "_LIVE_FAILURE_PROBE_AT", {})


def _install_dead_endpoint(monkeypatch) -> None:
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused to " + str(request.url))

    def client_factory(**kwargs) -> httpx.AsyncClient:
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("auto_router.providers.httpx.AsyncClient", client_factory)


def _excluded_by_liveness(provider_name: str, report: dict) -> bool:
    engine = PolicyEngine(ProviderRegistry(), PolicyRegistry(), "auto/default")
    engine.provider_health = {provider_name: report}
    return engine._provider_liveness_dead(provider_name)


def test_safe_endpoint_names_runtime_without_leaking_secrets() -> None:
    assert (
        _safe_endpoint("https://user:secret@host:1234/v1/models?token=abc#frag")
        == "https://host:1234/v1/models"
    )


def test_dead_lmstudio_endpoint_is_named_and_excluded_without_circuit_failures(
    tmp_path, monkeypatch
) -> None:
    _isolate_probe_state(monkeypatch)
    _install_dead_endpoint(monkeypatch)
    providers = ProviderRegistry(providers=[_provider()])
    state = _state(tmp_path, providers)

    records = asyncio.run(routes.refresh_provider_models(state, providers.enabled()))

    assert records[0]["ok"] is False
    assert "http://100.64.43.123:1234/api/v1/models" in records[0]["error"]
    assert "ConnectError" in records[0]["error"]
    assert "connection refused to" not in records[0]["error"]

    report = state.model_registry.provider_health_reports()[0]
    assert report["provider"] == "lmstudio-x1-370"
    assert report["ok"] is False
    assert report["stale"] is False
    assert _excluded_by_liveness("lmstudio-x1-370", report) is True
    assert state.circuits.snapshot() == []


def test_failure_heartbeat_keeps_dead_endpoint_excluded_after_probe_ttl(
    tmp_path, monkeypatch
) -> None:
    _isolate_probe_state(monkeypatch)
    _install_dead_endpoint(monkeypatch)
    clock = [1_700_000_000]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    providers = ProviderRegistry(providers=[_provider()])
    state = _state(tmp_path, providers)

    asyncio.run(routes.refresh_provider_models(state, providers.enabled()))
    assert len(state.model_registry.recent_probes(limit=100)) == 1

    # Beyond the 300s failure-snapshot TTL: without a heartbeat the report goes
    # stale, policy stops excluding, and request attempts flap the breaker.
    clock[0] += 301
    asyncio.run(routes.refresh_provider_models(state, providers.enabled()))

    probes = state.model_registry.recent_probes(limit=100)
    assert len(probes) == 2
    report = state.model_registry.provider_health_reports()[0]
    assert report["stale"] is False
    assert _excluded_by_liveness("lmstudio-x1-370", report) is True
    assert state.circuits.snapshot() == []


def test_stable_healthy_provider_does_not_rewrite_probe_every_poll(tmp_path, monkeypatch) -> None:
    _isolate_probe_state(monkeypatch)
    providers = ProviderRegistry(providers=[_provider()])
    state = _state(tmp_path, providers)

    async def healthy_fetch(provider: ProviderConfig):
        return [{"id": "toolcall-v5-3b"}]

    monkeypatch.setattr(routes, "fetch_provider_models", healthy_fetch)
    asyncio.run(routes.refresh_provider_models(state, providers.enabled()))
    asyncio.run(routes.refresh_provider_models(state, providers.enabled()))

    assert len(state.model_registry.recent_probes(limit=100)) == 1
    assert state.model_registry.provider_health_reports()[0]["ok"] is True


def test_background_probeable_providers_include_local_npu(tmp_path) -> None:
    providers = ProviderRegistry(
        providers=[
            _provider(),
            _provider(
                "fastflowlm-x1-npu",
                provider_type="openai_compatible",
                base_url=NPU_URL,
            ),
            _provider("cerebras", provider_type="openai_compatible", quota_class="fast_api"),
        ]
    )

    names = [provider.name for provider in routes.background_probeable_providers(providers.providers)]

    assert names == ["lmstudio-x1-370", "fastflowlm-x1-npu"]


def test_refresh_task_probes_local_npu_endpoint(monkeypatch) -> None:
    providers = ProviderRegistry(
        providers=[
            _provider("fastflowlm-x1-npu", provider_type="openai_compatible", base_url=NPU_URL),
            _provider("cerebras", provider_type="openai_compatible", quota_class="fast_api"),
        ]
    )
    state = SimpleNamespace(providers=providers)
    probed: list[str] = []

    async def fake_refresh(_state, selected):
        probed.extend(provider.name for provider in selected)
        return []

    async def fake_merge(_state):
        return 0

    class StopLoop(Exception):
        pass

    sleeps = 0

    async def fake_sleep(_seconds):
        nonlocal sleeps
        sleeps += 1
        if sleeps > 1:
            raise StopLoop

    monkeypatch.setattr(main_module, "state", state)
    monkeypatch.setattr(main_module, "refresh_provider_models", fake_refresh)
    monkeypatch.setattr(main_module, "merge_discovered_lmstudio_providers", fake_merge)
    monkeypatch.setattr(main_module, "asyncio", SimpleNamespace(sleep=fake_sleep))

    with pytest.raises(StopLoop):
        asyncio.run(main_module.refresh_live_models_task())

    assert probed == ["fastflowlm-x1-npu"]


@pytest.mark.asyncio
async def test_lmstudio_health_names_both_failed_endpoints(monkeypatch) -> None:
    _install_dead_endpoint(monkeypatch)
    provider = LMStudioProvider(_provider())

    health = await provider.health()

    assert health.ok is False
    assert "http://100.64.43.123:1234/api/v1/models" in health.detail
    assert "http://100.64.43.123:1234/v1/models" in health.detail
    assert "connection refused to" not in health.detail
