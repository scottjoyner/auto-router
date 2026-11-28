"""Hermetic simulations of the live-provider inventory paths.

The opt-in live tests verify these behaviors against real tailnet endpoints.
These tests exercise the same pure logic with synthetic inventory JSON/config
and monkeypatched lookups so no provider is ever contacted.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx

from auto_router import config as config_module
from auto_router import live_model_routes as routes
from auto_router.config import (
    AgentWorkerRegistry,
    _project_live_models,
    load_context_snapshot,
    load_provider_registry,
)
from auto_router.live_models import LiveModelCache, LiveModelSnapshot
from auto_router.model_registry import ModelRegistryStore
from auto_router.models import ProviderConfig
from auto_router.providers import normalize_model_record

MACBOOK_PROVIDER = "lmstudio-scotts-macbook-air"
LIVE_REASONING_ID = "qwen3.5-0.8b-claude-4.6-opus-reasoning-distilled"
BOOTSTRAP_MODEL_ID = "qwen3.5-0.8b-mlx"
TOOL_CALL_ID = "refinedtoolcallv5-3b"


def _write_provider_config(tmp_path: Path) -> Path:
    config_path = tmp_path / "providers.yaml"
    config_path.write_text(
        f"""
providers:
  - name: {MACBOOK_PROVIDER}
    type: lmstudio
    node_id: scotts-macbook-air
    enabled: true
    base_url: http://scotts-macbook-air.tailcb8954.ts.net:1234/v1
    priority: 150
    quota_class: local
    models:
      - alias: local/quick-iterate
        provider_model: {BOOTSTRAP_MODEL_ID}
        capabilities: [chat, low_latency]
      - alias: local/tool-call
        provider_model: {TOOL_CALL_ID}
        capabilities: [chat, tool_use]
""",
        encoding="utf-8",
    )
    return config_path


def _bootstrap_state(tmp_path: Path):
    providers = load_provider_registry(_write_provider_config(tmp_path))
    context = load_context_snapshot(tmp_path / "context.yaml", providers, AgentWorkerRegistry())
    return providers, context


def _live_snapshot(provider: str, models: list[dict], ok: bool = True) -> LiveModelSnapshot:
    # A failed LiveModelCache.refresh_provider() always carries an empty list.
    return LiveModelSnapshot(
        provider=provider,
        ok=ok,
        fetched_at=100,
        expires_at=200,
        models=models if ok else [],
        error=None if ok else "provider unreachable",
    )


def _loaded_record(model_id: str, owned_by: str = "local") -> dict:
    return {
        "id": model_id,
        "object": "model",
        "owned_by": owned_by,
        "raw": {"loaded_instances": [{"instance_id": "instance-1"}]},
    }


def test_macbook_live_model_ids_resolve_from_synthetic_inventory(tmp_path: Path) -> None:
    """The IDs only observable on the live node resolve after a successful poll."""
    providers, context = _bootstrap_state(tmp_path)
    provider = next(item for item in providers.providers if item.name == MACBOOK_PROVIDER)
    assert provider.node_id == "scotts-macbook-air"
    assert provider.base_url.endswith("scotts-macbook-air.tailcb8954.ts.net:1234/v1")
    assert context.model_for(LIVE_REASONING_ID) is None

    projected = _project_live_models(
        context,
        providers,
        [
            _live_snapshot(
                MACBOOK_PROVIDER,
                [_loaded_record(LIVE_REASONING_ID), _loaded_record(TOOL_CALL_ID)],
            )
        ],
    )

    live_model = projected.model_for(LIVE_REASONING_ID)
    assert live_model is not None
    assert live_model.model_id == f"{MACBOOK_PROVIDER}.{LIVE_REASONING_ID}"
    assert live_model.provider_model == LIVE_REASONING_ID
    assert live_model.provider == MACBOOK_PROVIDER
    assert live_model.node_id == "scotts-macbook-air"
    assert live_model.local is True
    assert projected.model_for(TOOL_CALL_ID) is not None
    assert projected.model_for("local/tool-call") is not None
    # The live inventory is authoritative about what is resident: a bootstrap
    # model absent from the report is dropped, while a reported one is merged.
    assert projected.model_for(BOOTSTRAP_MODEL_ID) is None
    retained = projected.model_for(TOOL_CALL_ID)
    assert retained is not None and "local/tool-call" in retained.aliases


def test_projection_precedence_and_fail_closed_snapshots(tmp_path: Path) -> None:
    """Live records overlay bootstrap metadata; failed/unknown sources never win."""
    providers, context = _bootstrap_state(tmp_path)
    projected = _project_live_models(
        context,
        providers,
        [
            _live_snapshot(
                MACBOOK_PROVIDER,
                [
                    _loaded_record(LIVE_REASONING_ID),
                    {"id": TOOL_CALL_ID, "owned_by": "acme", "capabilities": ["vision"]},
                ],
            ),
            _live_snapshot(MACBOOK_PROVIDER, [_loaded_record("unverified-model")], ok=False),
            _live_snapshot("ghost-provider", [_loaded_record("ghost-model")]),
        ],
    )

    merged = projected.model_for(TOOL_CALL_ID)
    assert merged is not None
    assert "acme" in merged.detail
    assert "local/tool-call" in merged.aliases  # bootstrap aliases survive
    assert {"chat", "tool_use", "vision"} <= merged.capabilities  # union, live wins on new caps
    assert projected.model_for("unverified-model") is None
    assert projected.model_for("ghost-model") is None
    assert projected.model_for(BOOTSTRAP_MODEL_ID) is None  # authoritative successful inventory
    assert len(projected.models_for_provider(MACBOOK_PROVIDER)) == 2


def test_failed_refresh_keeps_bootstrap_models_unverified_models_rejected(tmp_path: Path) -> None:
    """A provider outage must not drop configured models or admit new IDs."""
    providers, context = _bootstrap_state(tmp_path)
    failed = _live_snapshot(MACBOOK_PROVIDER, [_loaded_record(LIVE_REASONING_ID)], ok=False)

    projected = _project_live_models(context, providers, [failed])

    assert projected.model_for(BOOTSTRAP_MODEL_ID) is not None
    assert projected.model_for(TOOL_CALL_ID) is not None
    assert projected.model_for(LIVE_REASONING_ID) is None
    assert {model.model_id for model in projected.models} == {
        model.model_id for model in context.models
    }


def test_synthetic_graph_inventory_json_is_parsed(tmp_path: Path) -> None:
    """Graph-object inventory JSON is normalized into provider-scoped model IDs."""
    providers = load_provider_registry(_write_provider_config(tmp_path))
    inventory = {
        "graph_objects": [
            {
                "kind": "node",
                "properties": {"node_id": "scotts-macbook-air", "display_name": "MacBook Air"},
            },
            {
                "kind": "provider",
                "properties": {"provider": MACBOOK_PROVIDER, "node_id": "scotts-macbook-air"},
            },
            {
                "kind": "model",
                "properties": {
                    "model_id": f"{MACBOOK_PROVIDER}.{LIVE_REASONING_ID}",
                    "provider": MACBOOK_PROVIDER,
                    "provider_model": LIVE_REASONING_ID,
                    "aliases": ["local/live-reasoning"],
                    "capabilities": ["chat", "local_only"],
                },
            },
        ]
    }
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")

    snapshot = load_context_snapshot(inventory_path, providers, AgentWorkerRegistry())

    assert snapshot.projection_status() == "bootstrap"
    assert snapshot.node_for("scotts-macbook-air") is not None
    model = snapshot.model_for(LIVE_REASONING_ID)
    assert model is not None
    assert model.model_id == f"{MACBOOK_PROVIDER}.{LIVE_REASONING_ID}"
    assert "local/live-reasoning" in model.aliases
    assert "local_only" in model.capabilities
    # Bootstrap models remain unless a *live* inventory supersedes them.
    assert snapshot.model_for(BOOTSTRAP_MODEL_ID) is not None


def test_http_inventory_failure_falls_back_to_bootstrap(monkeypatch, tmp_path: Path) -> None:
    """An unreachable inventory endpoint degrades to bootstrap, not empty routing."""
    providers = load_provider_registry(_write_provider_config(tmp_path))

    def boom(url: str, timeout: float) -> httpx.Response:
        raise httpx.ConnectError("synthetic inventory outage")

    monkeypatch.setattr(config_module.httpx, "get", boom)
    snapshot = load_context_snapshot(
        "https://inventory.example.test/graph.json", providers, AgentWorkerRegistry()
    )

    assert snapshot.projection_status() == "bootstrap_fallback"
    assert snapshot.is_projection_degraded() is True
    assert "synthetic inventory outage" in snapshot.projection_error()
    assert snapshot.metadata["projection_loaded"] is False
    assert snapshot.metadata["projection_reachable"] is False
    assert snapshot.model_for(BOOTSTRAP_MODEL_ID) is not None


def test_normalize_and_registry_inventory_round_trip(tmp_path: Path) -> None:
    """Synthetic /v1/models payloads normalize and persist as latest inventory."""
    openai_record = normalize_model_record({"id": LIVE_REASONING_ID, "owned_by": "local"})
    lmstudio_record = normalize_model_record(
        {"key": TOOL_CALL_ID, "display_name": "Tool Call 3B", "publisher": "deepreinforce-ai"}
    )
    assert openai_record["id"] == LIVE_REASONING_ID
    assert lmstudio_record["id"] == TOOL_CALL_ID
    assert lmstudio_record["owned_by"] == "deepreinforce-ai"

    registry = ModelRegistryStore(f"sqlite:///{tmp_path / 'registry.sqlite3'}")
    old = _live_snapshot(MACBOOK_PROVIDER, [{"id": BOOTSTRAP_MODEL_ID}])
    new = _live_snapshot(MACBOOK_PROVIDER, [{"id": LIVE_REASONING_ID}, {"id": TOOL_CALL_ID}])
    registry.save_snapshot(old)
    registry.save_probe(old, latency_ms=12)
    registry.save_snapshot(new)
    probe = registry.save_probe(new, latency_ms=12, previous_snapshot=old)

    inventory = registry.latest_inventory()

    assert probe["drift"] is True
    assert set(probe["changed_models"]) == {BOOTSTRAP_MODEL_ID, LIVE_REASONING_ID, TOOL_CALL_ID}
    assert len(inventory) == 1
    assert inventory[0].provider == MACBOOK_PROVIDER
    assert [item["id"] for item in inventory[0].models] == [LIVE_REASONING_ID, TOOL_CALL_ID]
    assert inventory[0].drift is True
    assert inventory[0].signature != inventory[0].previous_signature
    assert registry.summary()["ok"] == 1


def test_sync_only_advertises_loaded_models(tmp_path: Path) -> None:
    """LM Studio's catalog is not a loaded-model inventory (fail-closed)."""
    providers = load_provider_registry(_write_provider_config(tmp_path))
    state = SimpleNamespace(providers=providers, live_models=LiveModelCache(ttl_seconds=60))
    state.live_models.put(
        _live_snapshot(
            MACBOOK_PROVIDER,
            [
                _loaded_record(LIVE_REASONING_ID),
                {"id": "not-resident", "loaded": False, "raw": {"loaded_instances": []}},
            ],
        )
    )

    changed = routes.sync_live_models_to_providers(state)

    provider = next(item for item in providers.providers if item.name == MACBOOK_PROVIDER)
    assert changed == 1
    assert [model.provider_model for model in provider.models] == [LIVE_REASONING_ID]
    assert "not-resident" not in {model.provider_model for model in provider.models}


def test_sync_ignores_failed_snapshot(tmp_path: Path) -> None:
    """An errored poll cannot rewrite the provider's advertised model set."""
    providers = load_provider_registry(_write_provider_config(tmp_path))
    state = SimpleNamespace(providers=providers, live_models=LiveModelCache(ttl_seconds=60))
    state.live_models.put(
        _live_snapshot(MACBOOK_PROVIDER, [_loaded_record(LIVE_REASONING_ID)], ok=False)
    )
    original = [model.provider_model for model in providers.providers[0].models]

    assert routes.sync_live_models_to_providers(state) == 0
    assert [model.provider_model for model in providers.providers[0].models] == original


def test_refresh_hydrates_context_only_from_successful_inventory(tmp_path, monkeypatch) -> None:
    """Refresh projects a synthetic inventory; a fetch error stays fail-closed."""
    providers, context = _bootstrap_state(tmp_path)
    state = SimpleNamespace(
        providers=providers,
        context=context,
        live_models=LiveModelCache(ttl_seconds=60),
        model_registry=ModelRegistryStore(f"sqlite:///{tmp_path / 'refresh.sqlite3'}"),
        policy_engine=SimpleNamespace(context=None),
    )
    monkeypatch.setitem(routes._LIVE_OK_STATE, MACBOOK_PROVIDER, None)
    monkeypatch.setitem(routes._LIVE_SIG_STATE, MACBOOK_PROVIDER, None)

    async def fake_fetch(provider: ProviderConfig):
        assert provider.name == MACBOOK_PROVIDER
        return [
            normalize_model_record(_loaded_record(LIVE_REASONING_ID)),
            normalize_model_record(_loaded_record(TOOL_CALL_ID)),
        ]

    monkeypatch.setattr(routes, "fetch_provider_models", fake_fetch)
    provider = next(item for item in providers.providers if item.name == MACBOOK_PROVIDER)

    records = asyncio.run(routes.refresh_provider_models(state, [provider]))

    assert records[0]["ok"] is True
    assert records[0]["model_count"] == 2
    assert state.context.model_for(LIVE_REASONING_ID) is not None
    assert state.policy_engine.context is state.context
    assert state.context.model_for(BOOTSTRAP_MODEL_ID) is None

    async def failing_fetch(_: ProviderConfig):
        raise RuntimeError("synthetic provider outage")

    monkeypatch.setattr(routes, "fetch_provider_models", failing_fetch)
    outage_context = _bootstrap_state(tmp_path)[1]
    state.context = outage_context
    state.policy_engine.context = None
    monkeypatch.setitem(routes._LIVE_OK_STATE, MACBOOK_PROVIDER, None)
    monkeypatch.setitem(routes._LIVE_SIG_STATE, MACBOOK_PROVIDER, None)

    errors = asyncio.run(routes.refresh_provider_models(state, [provider]))

    assert errors[0]["ok"] is False
    assert "synthetic provider outage" in (errors[0]["error"] or "")
    assert state.context.model_for(LIVE_REASONING_ID) is None
    assert state.context.model_for(BOOTSTRAP_MODEL_ID) is not None
