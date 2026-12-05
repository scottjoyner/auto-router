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
    # macbook-air is Apple Silicon, so it serves the MLX build of the 0.8B.
    # e473e48 switched this entry from the llama.cpp build to qwen3.5-0.8b-mlx
    # (its runtime_instance_id still reads ...qwen3.5-0.8b-mlx) and this assertion
    # was never updated to match. The Opus-distilled build moved to the
    # OptiPlex/Deathstar hosts in the same fleet refresh.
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
    # The NPU binds on the Docker host, not inside the router container.
    assert provider.base_url == "http://host.docker.internal:1236/v1"
    assert provider.access_urls == ["http://host.docker.internal:1236/v1"]
    assert provider.runtime_version == "ryzenai-1.4.0"
    assert str(provider.quota_class) == "local"
    assert provider.priority >= 200  # cheap tier: never a default reasoning pick
    assert provider.parallel_slots == 1
    assert provider.queue_limit == 0
    assert [model.provider_model for model in provider.models] == ["xwing-npu-qwen2.5-0.5b"]

    model = provider.models[0]
    # Identity fields are required by signed runtime projection validation.
    assert model.model_instance_id == "xwing-npu-qwen2.5-0.5b-int4"
    assert model.artifact_fingerprint == "sha256:xwing-npu-qwen2.5-0.5b-int4"
    assert model.quantization == "int4"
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


def test_xwing_npu_base_url_can_be_overridden(monkeypatch) -> None:
    config_path = Path(__file__).resolve().parents[1] / "config" / "providers.yaml"
    monkeypatch.setenv("XWING_NPU_BASE_URL", "http://xwing.tailcb8954.ts.net:1236/v1")

    registry = load_provider_registry(config_path)
    provider = next(
        provider for provider in registry.providers if provider.name == "npu-xwing-qwen-0.5b"
    )

    assert provider.base_url == "http://xwing.tailcb8954.ts.net:1236/v1"
    assert provider.access_urls == ["http://xwing.tailcb8954.ts.net:1236/v1"]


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


def test_graph_sensing_calls_are_not_npu_short_task_work() -> None:
    """Graph/sensing MCP calls need full tool-capable workers, not the NPU.

    The committed fleet declares ``npu-xwing-qwen-0.5b`` (:1236) as a low-priority
    auxiliary tier: it advertises quick_iteration/low_latency but no tool_use or
    reasoning. A graph/sensing call is a tool-bearing reasoning task, so it must
    stay on a full worker and must never be classified into a short-task
    quick-iteration draft (where that NPU would otherwise be eligible).
    """
    from auto_router.models import RouterRequest, StagePurpose
    from auto_router.policy import PolicyEngine

    config_root = Path(__file__).resolve().parents[1] / "config"
    providers = load_provider_registry(config_root / "providers.yaml")
    policies = load_policy_registry(config_root / "policies.yaml")
    engine = PolicyEngine(providers, policies, default_profile="interactive_balanced")
    request = RouterRequest(
        request_id="graph-sensing-1",
        route="chat_completions",
        metadata={
            "task_kind": "graph",
            "task_family": "sensing",
            "service_type": "graph_database",
        },
        tools=[{"type": "function", "function": {"name": "graph.query"}}],
    )

    plan = engine.plan(request)

    # Full-workload final stage, not a quick/short-task draft profile.
    assert plan.profile_name not in {"local_planner", "flash_start_planner"}
    assert plan.stages[0].purpose == StagePurpose.final
    assert "quick_iteration" not in plan.stages[0].required_capabilities
    # Capability gate: graph/sensing tools require tool_use, which the auxiliary
    # :1236 NPU does not advertise, so it cannot be selected for any stage.
    assert plan.stages[0].candidates
    for stage in plan.stages:
        for candidate in stage.candidates:
            assert "tool_use" in candidate.model.capabilities
            assert candidate.provider.name != "npu-xwing-qwen-0.5b"
            assert "1236" not in candidate.provider.base_url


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


def test_deathstar_lfm3_omni_q8_is_a_bounded_llama_cpp_provider() -> None:
    from auto_router.providers import OpenAICompatibleProvider, build_provider

    config_path = Path(__file__).resolve().parents[1] / "config" / "providers.yaml"
    registry = load_provider_registry(config_path)
    provider = next(p for p in registry.providers if p.name == "llama-cpp-deathstar-omni-q8")
    model = next(m for m in provider.models if m.alias == "local/deathstar-lfm3-omni-2b-q8")

    assert provider.type == "llama_cpp"
    assert provider.node_id == "deathstar"
    assert provider.runtime_instance_id == "deathstar-rx480-lfm3-omni-2b-q8-1236"
    assert provider.runtime_kind == "llama.cpp"
    assert provider.runtime_version == "0.7.0-dev (build 0, commit unknown)"
    assert provider.headless is True
    assert provider.base_url == "http://100.78.106.121:1236/v1"
    assert provider.access_urls == ["http://100.78.106.121:1236/v1"]
    assert provider.parallel_slots == 1
    assert provider.queue_limit == 0
    assert provider.queue_timeout_seconds == 0
    assert provider.allow_agent_runtime is False
    assert provider.allow_code_execution is False
    assert model.provider_model == "deathstar-lfm3-omni-2b-q8-rx480"
    assert model.model_instance_id == "deathstar-rx480-lfm3-omni-2b-q8-20261205"
    assert model.artifact_fingerprint == "sha256:59118f661eaacb93d204723d76355b53347f0940b508c11412f6290fd49158d4"
    assert model.quantization == "Q8_0"
    assert model.context_window == 8192
    assert {"chat", "low_latency", "local_only", "classification"}.issubset(model.capabilities)
    assert "tool_use" not in model.capabilities
    assert "hermes_worker" not in model.capabilities
    assert isinstance(build_provider(provider), OpenAICompatibleProvider)


def test_deathstar_context_selects_q8_and_blocks_legacy_lmstudio() -> None:
    import yaml

    context_path = Path(__file__).resolve().parents[1] / "config" / "context.yaml"
    context = yaml.safe_load(context_path.read_text(encoding="utf-8"))
    node = next(n for n in context["nodes"] if n["node_id"] == "deathstar")
    q8_service = next(s for s in node["services"] if s["service_id"] == "deathstar.lfm3.omni.q8")
    assert q8_service["url"] == "http://100.78.106.121:1236/v1"
    assert q8_service["status"] == "online"
    assert "8192 context" in q8_service["detail"]
    providers = {p["provider"]: p for p in context["providers"]}
    assert providers["lmstudio-deathstar"]["blocked"] is True
    assert providers["llama-cpp-deathstar-omni-q8"]["blocked"] is False


def test_deathstar_q8_is_first_for_local_low_latency_requests() -> None:
    from auto_router.config import load_agent_worker_registry, load_context_snapshot
    from auto_router.models import RouterRequest
    from auto_router.policy import PolicyEngine

    root = Path(__file__).resolve().parents[1]
    providers = load_provider_registry(root / "config" / "providers.yaml")
    policies = load_policy_registry(root / "config" / "policies.yaml")
    agents = load_agent_worker_registry(root / "config" / "agent_workers.yaml")
    context = load_context_snapshot(root / "config" / "context.yaml", providers, agents)
    engine = PolicyEngine(providers, policies, "interactive_balanced", context)
    request = RouterRequest(
        request_id="deathstar-q8-low-latency-policy-test",
        route="chat_completions",
        local_only=True,
        required_capabilities={"chat", "low_latency"},
    )

    plan = engine.plan(request)
    assert plan.stages[0].candidates[0].provider.name == "llama-cpp-deathstar-omni-q8"
    assert plan.stages[0].candidates[0].model.provider_model == "deathstar-lfm3-omni-2b-q8-rx480"

def test_deathstar_q8_explicit_alias_routes_directly_to_the_verified_baseline() -> None:
    from auto_router.config import load_agent_worker_registry, load_context_snapshot
    from auto_router.models import RouterRequest
    from auto_router.policy import PolicyEngine

    root = Path(__file__).resolve().parents[1]
    providers = load_provider_registry(root / "config" / "providers.yaml")
    policies = load_policy_registry(root / "config" / "policies.yaml")
    agents = load_agent_worker_registry(root / "config" / "agent_workers.yaml")
    context = load_context_snapshot(root / "config" / "context.yaml", providers, agents)
    engine = PolicyEngine(providers, policies, "interactive_balanced", context)
    request = RouterRequest(
        request_id="deathstar-q8-explicit-baseline-route",
        route="chat_completions",
        model="local/deathstar-lfm3-omni-2b-q8",
        local_only=True,
        required_capabilities={"chat"},
    )

    plan = engine.plan(request)
    assert plan.profile_name == "exact_model"
    assert plan.stages[0].candidates[0].provider.name == "llama-cpp-deathstar-omni-q8"
    assert plan.stages[0].candidates[0].model.provider_model == "deathstar-lfm3-omni-2b-q8-rx480"

def test_deathstar_q8_projection_is_fully_identified_and_private(monkeypatch) -> None:
    import time
    from auto_router.runtime_projection import (
        projection_checksum,
        projection_signature,
        validate_projection_document,
    )

    monkeypatch.setenv("AUTO_ROUTER_STRICT_OFFLINE", "true")
    monkeypatch.delenv("DEATHSTAR_LFM3_OMNI_Q8_BASE_URL", raising=False)
    provider = next(
        p for p in load_provider_registry(
            Path(__file__).resolve().parents[1] / "config" / "providers.yaml"
        ).providers
        if p.name == "llama-cpp-deathstar-omni-q8"
    )
    now = 1_700_000_000_000
    payload = {
        "schema_version": "1",
        "source": "assistx",
        "generation": 1,
        "revision": "deathstar-q8-runtime-identity-v1",
        "generated_at_ms": now,
        "expires_at_ms": now + 60_000,
        "providers": [provider.model_dump(mode="json")],
    }
    secret = "deathstar-q8-projection-test"
    payload["checksum"] = projection_checksum(payload)
    payload["signature"] = projection_signature(
        payload["generation"], payload["checksum"],
        payload["generated_at_ms"], payload["expires_at_ms"], secret
    )
    document = validate_projection_document(payload, secret=secret, now_ms=now + 1)
    assert document.providers[0].models[0].artifact_fingerprint.startswith("sha256:")
    assert document.providers[0].models[0].quantization == "Q8_0"
    assert document.providers[0].allow_code_execution is False
    assert document.providers[0].allow_agent_runtime is False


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
