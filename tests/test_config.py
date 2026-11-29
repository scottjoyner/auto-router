from pathlib import Path

from auto_router.config import load_policy_registry, load_provider_registry


def test_load_provider_registry(tmp_path: Path) -> None:
    config = tmp_path / "providers.yaml"
    config.write_text(
        """
providers:
  - name: local
    type: lmstudio
    enabled: true
    base_url: http://localhost:1234/v1
    quota_class: local
    models:
      - alias: local/default
        provider_model: local/default
        capabilities: [chat, code]
""",
        encoding="utf-8",
    )

    registry = load_provider_registry(config)

    assert len(registry.providers) == 1
    assert registry.providers[0].models[0].alias == "local/default"
    assert "chat" in registry.providers[0].models[0].capabilities


def test_macbook_air_provider_registry_includes_live_tailnet_models() -> None:
    config_path = Path(__file__).resolve().parents[1] / "config" / "providers.yaml"

    registry = load_provider_registry(config_path)
    provider = next(provider for provider in registry.providers if provider.name == "lmstudio-scotts-macbook-air")

    assert provider.node_id == "scotts-macbook-air"
    assert provider.enabled is True
    assert provider.base_url.endswith("scotts-macbook-air.tailcb8954.ts.net:1234/v1")
    model_ids = {model.provider_model for model in provider.models}
    # The 2026-08-17 fleet refresh replaced the Opus-distilled 0.8B build with
    # the MLX build on this host; the Opus build now lives on OptiPlex/Deathstar.
    assert "qwen3.5-0.8b-mlx" in model_ids
    assert "refinedtoolcallv5-3b" in model_ids


def test_xwing_npu_provider_is_low_priority_short_task_tier() -> None:
    from auto_router.offline_guard import validate_offline_provider_config

    config_path = Path(__file__).resolve().parents[1] / "config" / "providers.yaml"

    assert validate_offline_provider_config(config_path, env={}) == []

    registry = load_provider_registry(config_path)
    provider = next(
        provider for provider in registry.providers if provider.name == "npu-xwing-qwen-0.5b"
    )

    assert provider.type == "openai_compatible"
    assert provider.node_id == "xwing"
    assert provider.enabled is True
    assert provider.base_url.endswith("127.0.0.1:1236/v1")
    assert str(provider.quota_class) == "local"
    assert provider.priority >= 200  # cheap tier: never a default reasoning pick
    assert provider.parallel_slots == 1
    assert provider.queue_limit == 0
    assert [model.provider_model for model in provider.models] == ["xwing-npu-qwen2.5-0.5b"]

    model = provider.models[0]
    for capability in (
        "chat",
        "low_latency",
        "quick_iteration",
        "classification",
        "memory_constrained",
    ):
        assert capability in model.capabilities
    for capability in ("reasoning", "large_context", "code", "hermes_worker"):
        assert capability not in model.capabilities
    assert "auxiliary_llm" in model.routing_roles
    assert "full_agent" not in model.routing_roles


def test_xwing_npu_is_excluded_from_reasoning_stage() -> None:
    from auto_router.models import PolicyStage, RouterRequest, StagePurpose
    from auto_router.policy import PolicyEngine

    config_root = Path(__file__).resolve().parents[1] / "config"
    providers = load_provider_registry(config_root / "providers.yaml")
    policies = load_policy_registry(config_root / "policies.yaml")
    engine = PolicyEngine(providers, policies, default_profile="interactive_balanced")

    stage = engine._build_stage(
        PolicyStage(purpose=StagePurpose.refine, required_capabilities={"chat", "reasoning"}),
        RouterRequest(request_id="reasoning-1", route="chat_completions"),
    )

    assert all(candidate.provider.name != "npu-xwing-qwen-0.5b" for candidate in stage.candidates)


def test_load_policy_registry(tmp_path: Path) -> None:
    config = tmp_path / "policies.yaml"
    config.write_text(
        """
profiles:
  local_only:
    stages:
      - purpose: final
        provider_classes: [local]
        required_capabilities: [chat]
classification:
  default_profile: local_only
""",
        encoding="utf-8",
    )

    registry = load_policy_registry(config)

    assert "local_only" in registry.profiles
    assert registry.profiles["local_only"].stages[0].purpose == "final"



def test_build_agent_job_request_defaults() -> None:
    from auto_router.agent_jobs import build_agent_job_request

    request = build_agent_job_request({"task": "review this repo"})

    assert request.job_id
    assert request.preferred_workers == []


def test_load_context_snapshot_bootstraps_registries(tmp_path: Path) -> None:
    from auto_router.config import AgentWorkerRegistry, ProviderRegistry, load_context_snapshot
    from auto_router.models import AgentWorkerConfig, ModelConfig, ProviderConfig

    context_path = tmp_path / "context.yaml"
    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="local",
                type="lmstudio",
                base_url="http://localhost:1234/v1",
                quota_class="local",
                models=[ModelConfig(alias="local/default", provider_model="local/default", capabilities={"chat"})],
            ),
            ProviderConfig(
                name="cloud",
                type="openai_compatible",
                base_url="https://example.com/v1",
                quota_class="fast_free",
                models=[ModelConfig(alias="cloud/model", provider_model="cloud/model", capabilities={"chat"})],
            ),
        ]
    )
    agents = AgentWorkerRegistry(
        agent_workers=[
            AgentWorkerConfig(name="codex", type="codex", command="codex", enabled=True),
        ]
    )

    snapshot = load_context_snapshot(context_path, providers, agents)

    assert snapshot.local_provider_names() == ["local"]
    assert snapshot.free_api_provider_names() == ["cloud"]
    assert snapshot.running_local_node_names() == ["codex"]



def test_context_provider_alias_lookup() -> None:
    from auto_router.context import ContextProvider, ContextSnapshot, ExecutionLane

    snapshot = ContextSnapshot(
        providers=[
            ContextProvider(
                provider="lm_studio",
                lane=ExecutionLane.local,
                local=True,
                can_use_free_api=False,
                aliases=["lmstudio-r2d2", "local/default"],
            )
        ]
    )

    assert snapshot.provider_for("lmstudio-r2d2").provider == "lm_studio"
    assert snapshot.provider_for("local/default").provider == "lm_studio"


def test_project_live_models_merges_registry_snapshots_into_context(tmp_path: Path) -> None:
    from auto_router.config import AgentWorkerRegistry, ProviderRegistry, _project_live_models, load_context_snapshot
    from auto_router.live_models import LiveModelSnapshot
    from auto_router.models import ModelConfig, ProviderConfig

    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="cerebras",
                type="openai_compatible",
                base_url="https://api.cerebras.ai/v1",
                quota_class="fast_free",
                models=[
                    ModelConfig(
                        alias="cerebras/flash-reasoner",
                        provider_model="gpt-oss-120b",
                        capabilities={"chat", "streaming"},
                    )
                ],
            )
        ]
    )
    context = load_context_snapshot(tmp_path / "context.yaml", providers, AgentWorkerRegistry())
    projected = _project_live_models(
        context,
        providers,
        [
            LiveModelSnapshot(
                provider="cerebras",
                ok=True,
                fetched_at=100,
                expires_at=200,
                models=[
                    {"id": "gpt-oss-120b", "owned_by": "cerebras"},
                    {"id": "new-live-model", "owned_by": "cerebras"},
                ],
            )
        ],
    )

    model = projected.model_for("gpt-oss-120b")
    assert model is not None
    assert "gpt-oss-120b" in model.aliases
    assert projected.model_for("new-live-model") is not None
    assert projected.models_for_provider("cerebras")
    assert len(projected.models_for_provider("cerebras")) == 2
    assert projected.providers[0].models and len(projected.providers[0].models) == 2


def test_project_live_models_refreshes_lookup_after_repeated_projection(tmp_path: Path) -> None:
    from auto_router.config import (
        AgentWorkerRegistry,
        ProviderRegistry,
        _project_live_models,
        load_context_snapshot,
    )
    from auto_router.live_models import LiveModelSnapshot
    from auto_router.models import ProviderConfig

    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="cerebras",
                type="openai_compatible",
                base_url="https://api.cerebras.ai/v1",
                quota_class="fast_free",
            )
        ]
    )
    context = load_context_snapshot(tmp_path / "context.yaml", providers, AgentWorkerRegistry())
    # Prime the lookup indexes before projection, as request scoring does in the
    # mounted runtime (hydrate_live_models_from_registry reuses the same context).
    assert context.model_for("first-live-model") is None

    context = _project_live_models(
        context,
        providers,
        [
            LiveModelSnapshot(
                provider="cerebras",
                ok=True,
                fetched_at=100,
                expires_at=200,
                models=[{"id": "first-live-model"}],
            )
        ],
    )
    assert context.model_for("first-live-model") is not None

    context = _project_live_models(
        context,
        providers,
        [
            LiveModelSnapshot(
                provider="cerebras",
                ok=True,
                fetched_at=100,
                expires_at=200,
                models=[{"id": "second-live-model"}],
            )
        ],
    )
    assert context.model_for("second-live-model") is not None


def test_project_live_models_preserves_models_for_id_scoped_provider(tmp_path: Path) -> None:
    """A provider id different from its name must not detach its models."""
    from auto_router.config import (
        AgentWorkerRegistry,
        ProviderRegistry,
        _project_live_models,
        load_context_snapshot,
    )
    from auto_router.live_models import LiveModelSnapshot
    from auto_router.models import ModelConfig, ProviderConfig

    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                id="cerebras-live",
                name="cerebras",
                type="openai_compatible",
                base_url="https://api.cerebras.ai/v1",
                quota_class="fast_free",
                models=[
                    ModelConfig(
                        alias="cerebras/flash-reasoner",
                        provider_model="gpt-oss-120b",
                        capabilities={"chat"},
                    )
                ],
            )
        ]
    )
    context = load_context_snapshot(tmp_path / "context.yaml", providers, AgentWorkerRegistry())
    # Prime the cache as request scoring does before projection.
    assert context.model_for("gpt-oss-120b") is not None

    context = _project_live_models(
        context,
        providers,
        [
            LiveModelSnapshot(
                provider="cerebras-live",
                ok=True,
                fetched_at=100,
                expires_at=200,
                models=[
                    {"id": "gpt-oss-120b", "owned_by": "cerebras"},
                    {"id": "new-live-model", "owned_by": "cerebras"},
                ],
            )
        ],
    )

    provider = context.provider_for("cerebras")
    assert provider is not None
    assert {model.provider_model for model in provider.models} == {"gpt-oss-120b", "new-live-model"}
    # Both the canonical name and the id alias must resolve the same models.
    assert len(context.models_for_provider("cerebras")) == 2
    assert len(context.models_for_provider("cerebras-live")) == 2


def test_project_live_models_accepts_snapshot_keyed_by_provider_name(tmp_path: Path) -> None:
    """Live snapshots keyed by canonical name must project onto id-scoped configs."""
    from auto_router.config import (
        AgentWorkerRegistry,
        ProviderRegistry,
        _project_live_models,
        load_context_snapshot,
    )
    from auto_router.live_models import LiveModelSnapshot
    from auto_router.models import ProviderConfig

    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                id="cerebras-live",
                name="cerebras",
                type="openai_compatible",
                base_url="https://api.cerebras.ai/v1",
                quota_class="fast_free",
            )
        ]
    )
    context = load_context_snapshot(tmp_path / "context.yaml", providers, AgentWorkerRegistry())
    assert context.model_for("name-keyed-live-model") is None

    projected = _project_live_models(
        context,
        providers,
        [
            LiveModelSnapshot(
                provider="cerebras",
                ok=True,
                fetched_at=100,
                expires_at=200,
                models=[{"id": "name-keyed-live-model", "owned_by": "cerebras"}],
            )
        ],
    )

    assert projected.model_for("name-keyed-live-model") is not None
    assert any(model.provider == "cerebras-live" for model in projected.models)
    assert len(projected.models_for_provider("cerebras")) == 1


def test_project_live_models_keeps_shared_model_id_per_provider(tmp_path: Path) -> None:
    """Two providers serving the same model id must not steal each other's model."""
    from auto_router.config import (
        AgentWorkerRegistry,
        ProviderRegistry,
        _project_live_models,
        load_context_snapshot,
    )
    from auto_router.live_models import LiveModelSnapshot
    from auto_router.models import ModelConfig, ProviderConfig

    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                id="pa",
                name="alpha",
                type="openai_compatible",
                base_url="http://alpha.example/v1",
                quota_class="fast_free",
                models=[
                    ModelConfig(
                        alias="alpha/shared",
                        provider_model="shared-model",
                        capabilities={"chat"},
                    )
                ],
            ),
            ProviderConfig(
                id="pb",
                name="beta",
                type="openai_compatible",
                base_url="http://beta.example/v1",
                quota_class="fast_free",
                models=[
                    ModelConfig(
                        alias="beta/shared",
                        provider_model="shared-model",
                        capabilities={"chat"},
                    )
                ],
            ),
        ]
    )
    context = load_context_snapshot(tmp_path / "context.yaml", providers, AgentWorkerRegistry())
    projected = _project_live_models(
        context,
        providers,
        [
            LiveModelSnapshot(
                provider=provider_id,
                ok=True,
                fetched_at=100,
                expires_at=200,
                models=[{"id": "shared-model", "owned_by": "fleet"}],
            )
            for provider_id in ("pa", "pb")
        ],
    )

    assert {model.model_id for model in projected.models} == {"pa.shared-model", "pb.shared-model"}
    alpha_models = [model.model_id for model in projected.models_for_provider("alpha")]
    beta_models = [model.model_id for model in projected.models_for_provider("beta")]
    assert alpha_models == ["pa.shared-model"]
    assert beta_models == ["pb.shared-model"]
