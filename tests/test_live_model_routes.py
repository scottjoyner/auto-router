from __future__ import annotations

import asyncio
from types import SimpleNamespace

import auto_router.live_model_routes as live_model_routes
from auto_router.live_models import LiveModelCache
from auto_router.models import ProviderConfig


class _ReadOnlyModelRegistry:
    def __init__(self) -> None:
        self.saved = []

    def latest_for_provider(self, provider: str):
        return None

    def save_snapshot(self, snapshot) -> None:
        raise OSError("attempt to write a readonly database")

    def save_probe(self, snapshot, latency_ms=None, previous_snapshot=None):
        raise OSError("attempt to write a readonly database")


async def _fake_fetch_provider_models(provider: ProviderConfig):
    return [{"id": f"{provider.name}.model-1", "name": "Model One"}]


def test_refresh_provider_models_survives_registry_write_failures(monkeypatch) -> None:
    provider = ProviderConfig(
        name="lmstudio-xwing",
        type="lmstudio",
        base_url="http://127.0.0.1:1234/v1",
        enabled=True,
        quota_class="local",
    )
    state = SimpleNamespace(
        live_models=LiveModelCache(ttl_seconds=300),
        model_registry=_ReadOnlyModelRegistry(),
        signal_registry=SimpleNamespace(save_snapshot=lambda snapshot: None),
    )
    monkeypatch.setattr(live_model_routes, "fetch_provider_models", _fake_fetch_provider_models)

    records = asyncio.run(live_model_routes.refresh_provider_models(state, [provider]))

    assert len(records) == 1
    record = records[0]
    assert record["provider"] == "lmstudio-xwing"
    assert record["ok"] is True
    assert record["model_count"] == 1
    assert record["registry_error"] == "attempt to write a readonly database"
    assert record["probe"]["error"] == "attempt to write a readonly database"


def test_discovery_cannot_revive_disabled_provider_or_rewrite_configured_endpoint(monkeypatch) -> None:
    disabled = ProviderConfig(
        name="lmstudio-deathstar", type="lmstudio", enabled=False,
        base_url="http://127.0.0.1:1234/v1", node_id="deathstar", priority=220,
    )
    configured = ProviderConfig(
        name="lmstudio-xwing", type="lmstudio", enabled=True,
        base_url="http://127.0.0.1:1235/v1", node_id="xwing", priority=90,
        api_key_env="TEST_NATIVE_TOKEN",
    )
    newcomer = ProviderConfig(
        name="lmstudio-new", type="lmstudio",
        base_url="http://127.0.0.1:1237/v1",
    )
    state = SimpleNamespace(providers=SimpleNamespace(providers=[disabled, configured]))

    async def discovery(*args, **kwargs):
        return [
            disabled.model_copy(update={"enabled": True, "priority": 1}),
            configured.model_copy(update={
                "base_url": "http://127.0.0.1:9999/v1",
                "node_id": "other", "priority": 1,
            }),
            newcomer,
        ]

    monkeypatch.setattr(live_model_routes, "discovered_lmstudio_providers", discovery)
    assert asyncio.run(live_model_routes.merge_discovered_lmstudio_providers(state)) == 1
    assert state.providers.providers == [disabled, configured, newcomer]
    assert not state.providers.providers[0].enabled
    assert asyncio.run(live_model_routes.merge_discovered_lmstudio_providers(state)) == 0


def test_disabled_provider_ignores_stale_resident_model_snapshot() -> None:
    from auto_router.live_models import LiveModelSnapshot

    disabled = ProviderConfig(
        name="lmstudio-deathstar", type="lmstudio", enabled=False,
        base_url="http://127.0.0.1:1234/v1", models=[],
    )
    cache = LiveModelCache(ttl_seconds=300)
    cache.put(LiveModelSnapshot(
        provider=disabled.name, ok=True, fetched_at=1, expires_at=9999999999,
        models=[{"id": "retired-model", "loaded": True}],
    ))
    state = SimpleNamespace(
        providers=SimpleNamespace(providers=[disabled]), live_models=cache,
    )
    assert live_model_routes.sync_live_models_to_providers(state) == 0
    assert state.providers.providers[0].models == []
    assert not state.providers.providers[0].enabled
