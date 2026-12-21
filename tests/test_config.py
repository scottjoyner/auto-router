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


def test_macbook_air_provider_enabled_after_live_vision_completion() -> None:
    config_path = Path(__file__).resolve().parents[1] / "config" / "providers.yaml"

    registry = load_provider_registry(config_path)
    provider = next(provider for provider in registry.providers if provider.name == "lmstudio-scotts-macbook-air")

    assert provider.node_id == "scotts-macbook-air"
    assert provider.base_url.endswith(":1234/v1")
    assert provider.enabled is True
    assert provider.parallel_slots == 1
    model = provider.models[0]
    assert model.alias == "local/macbook-air-lfm3-omni-2b"
    assert model.provider_model == "lfm3-omni-2b"
    assert "vision" in model.capabilities
    # LM Studio currently rejects input_audio content parts on
    # /v1/chat/completions, so the router must not advertise audio.
    assert "audio" not in model.capabilities
    assert model.context_window == 4096


def test_deathstar_lfm3_omni_bf16_is_a_bounded_llama_cpp_provider() -> None:
    from auto_router.providers import OpenAICompatibleProvider, build_provider

    config_path = Path(__file__).resolve().parents[1] / "config" / "providers.yaml"
    registry = load_provider_registry(config_path)
    provider = next(p for p in registry.providers if p.name == "llama-cpp-deathstar-omni-q8")
    model = next(m for m in provider.models if m.alias == "local/deathstar-lfm3-omni-2b-bf16")

    assert provider.type == "llama_cpp"
    assert provider.node_id == "deathstar"
    assert provider.runtime_instance_id == "deathstar-rx480-lfm3-omni-2b-bf16-128k-20261221"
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
    assert model.provider_model == "deathstar-lfm3-omni-2b-bf16-rx480"
    assert model.model_instance_id == "deathstar-rx480-lfm3-omni-2b-bf16-20261221"
    assert model.artifact_fingerprint == "sha256:58a6d91f532e4685336ec90699d425f89f61bffa1b0bc685bf7ae9e09f72efff"
    assert model.quantization == "BF16"
    assert model.context_window == 128000
    assert {"chat", "low_latency", "local_only", "classification"}.issubset(model.capabilities)
    assert "tool_use" not in model.capabilities
    assert "hermes_worker" not in model.capabilities
    assert isinstance(build_provider(provider), OpenAICompatibleProvider)


def test_deathstar_context_selects_bf16_and_blocks_legacy_lmstudio() -> None:
    import yaml

    context_path = Path(__file__).resolve().parents[1] / "config" / "context.yaml"
    context = yaml.safe_load(context_path.read_text(encoding="utf-8"))
    node = next(n for n in context["nodes"] if n["node_id"] == "deathstar")
    q8_service = next(s for s in node["services"] if s["service_id"] == "deathstar.lfm3.omni.q8")
    assert q8_service["url"] == "http://100.78.106.121:1236/v1"
    assert q8_service["status"] == "online"
    assert "128000 context" in q8_service["detail"]
    providers = {p["provider"]: p for p in context["providers"]}
    assert providers["lmstudio-deathstar"]["blocked"] is True
    assert providers["llama-cpp-deathstar-omni-q8"]["blocked"] is False


def test_deathstar_bf16_explicit_alias_routes_directly_to_the_verified_baseline() -> None:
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
        request_id="deathstar-bf16-explicit-baseline-route",
        route="chat_completions",
        model="local/deathstar-lfm3-omni-2b-bf16",
        local_only=True,
        required_capabilities={"chat"},
    )

    plan = engine.plan(request)
    assert plan.profile_name == "exact_model"
    assert plan.stages[0].candidates[0].provider.name == "llama-cpp-deathstar-omni-q8"
    assert plan.stages[0].candidates[0].model.provider_model == "deathstar-lfm3-omni-2b-bf16-rx480"


def test_deathstar_bf16_has_best_policy_score_for_local_low_latency_requests() -> None:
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
        request_id="deathstar-bf16-low-latency-policy-score",
        route="chat_completions",
        local_only=True,
        required_capabilities={"chat", "low_latency"},
    )

    plan = engine.plan(request)
    ordered = sorted(plan.stages[0].candidates, key=lambda c: c.score)
    bf16 = next(c for c in ordered if c.provider.name == "llama-cpp-deathstar-omni-q8")
    assert bf16.model.provider_model == "deathstar-lfm3-omni-2b-bf16-rx480"
    # The R9700 primary lane outranks the 2B RX480 lane for interactive
    # requests; the RX480 lane still outranks the MacBook Air and Optiplex.
    assert ordered[0].provider.name == "strata-r9700"
    assert ordered[1] is bf16
    assert "tool_use" not in bf16.model.capabilities
    assert "hermes_worker" not in bf16.model.capabilities


def test_deathstar_bf16_projection_is_fully_identified_and_private(monkeypatch) -> None:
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
    assert document.providers[0].models[0].quantization == "BF16"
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
