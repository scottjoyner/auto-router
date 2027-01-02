from pathlib import Path

from auto_router.config import (
    PolicyRegistry,
    ProviderRegistry,
    load_policy_registry,
    load_provider_registry,
)
from auto_router.models import (
    ModelConfig,
    PolicyProfile,
    PolicyStage,
    Priority,
    ProviderConfig,
    RouterRequest,
    StagePurpose,
)
from auto_router.policy import PolicyEngine


def test_local_only_request_routes_only_to_local() -> None:
    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="cloud",
                type="openai_compatible",
                base_url="https://example.com/v1",
                quota_class="fast_free",
                models=[ModelConfig(alias="cloud/model", provider_model="cloud-model", capabilities={"chat"})],
            ),
            ProviderConfig(
                name="local",
                type="lmstudio",
                base_url="http://localhost:1234/v1",
                quota_class="local",
                models=[ModelConfig(alias="local/model", provider_model="local-model", capabilities={"chat"})],
            ),
        ]
    )
    policies = PolicyRegistry(
        profiles={
            "local_only": PolicyProfile(
                stages=[
                    PolicyStage(
                        purpose=StagePurpose.final,
                        provider_classes=["local"],
                        required_capabilities={"chat"},
                    )
                ]
            )
        }
    )
    engine = PolicyEngine(providers, policies, "local_only")
    request = RouterRequest(request_id="1", route="chat_completions", local_only=True)

    plan = engine.plan(request)

    assert plan.profile_name == "local_only"
    assert len(plan.stages[0].candidates) == 1
    assert plan.stages[0].candidates[0].provider.name == "local"


def test_high_priority_uses_high_priority_profile() -> None:
    providers = ProviderRegistry(providers=[])
    policies = PolicyRegistry(
        profiles={
            "high_priority_deliverable": PolicyProfile(stages=[]),
            "interactive_balanced": PolicyProfile(stages=[]),
            "iterative_review_handoff": PolicyProfile(stages=[]),
        }
    )
    engine = PolicyEngine(providers, policies, "interactive_balanced")
    request = RouterRequest(request_id="1", route="chat_completions", priority=Priority.critical)

    assert engine.classify_profile(request) == "high_priority_deliverable"


def test_finalized_workflow_uses_iterative_review_handoff_profile() -> None:
    providers = ProviderRegistry(providers=[])
    policies = PolicyRegistry(
        profiles={
            "iterative_review_handoff": PolicyProfile(stages=[]),
            "interactive_balanced": PolicyProfile(stages=[]),
        }
    )
    engine = PolicyEngine(providers, policies, "interactive_balanced")
    request = RouterRequest(
        request_id="1",
        route="chat_completions",
        metadata={"workflow_stage": "handoff", "finalized": True},
    )

    assert engine.classify_profile(request) == "iterative_review_handoff"
def test_exact_model_alias_is_honored() -> None:
    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="groq",
                type="openai_compatible",
                base_url="https://example.com/v1",
                quota_class="fast_free",
                models=[ModelConfig(alias="groq/fast", provider_model="llama", capabilities={"chat"})],
            )
        ]
    )
    policies = PolicyRegistry(profiles={"interactive_balanced": PolicyProfile(stages=[])})
    engine = PolicyEngine(providers, policies, "interactive_balanced")
    request = RouterRequest(request_id="1", route="chat_completions", model="groq/fast")

    plan = engine.plan(request)

    assert plan.profile_name == "exact_model"
    assert plan.stages[0].candidates[0].provider.name == "groq"
    assert plan.stages[0].candidates[0].model.provider_model == "llama"



def test_tool_request_requires_explicit_tool_use_capability() -> None:
    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="chat-only",
                type="lmstudio",
                base_url="http://chat-only:1234/v1",
                quota_class="local",
                models=[ModelConfig(
                    alias="local/chat-only",
                    provider_model="chat-only",
                    capabilities={"chat", "json", "hermes_worker"},
                )],
            ),
            ProviderConfig(
                name="tool-qualified",
                type="lmstudio",
                base_url="http://tool-qualified:1234/v1",
                quota_class="local",
                models=[ModelConfig(
                    alias="local/tool-qualified",
                    provider_model="tool-qualified",
                    capabilities={"chat", "json", "tool_use"},
                )],
            ),
        ]
    )
    policies = PolicyRegistry(profiles={
        "interactive_balanced": PolicyProfile(stages=[
            PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat"})
        ])
    })
    engine = PolicyEngine(providers, policies, "interactive_balanced")
    request = RouterRequest(
        request_id="tool-1",
        route="chat_completions",
        tools=[{"type": "function", "function": {"name": "terminal"}}],
    )

    plan = engine.plan(request)

    assert plan.stages[0].required_capabilities == {"chat", "tool_use"}
    assert [c.provider.name for c in plan.stages[0].candidates] == ["tool-qualified"]


def test_exact_model_tool_request_fails_closed_without_tool_use() -> None:
    providers = ProviderRegistry(providers=[
        ProviderConfig(
            name="local",
            type="lmstudio",
            base_url="http://localhost:1234/v1",
            quota_class="local",
            models=[ModelConfig(
                alias="local/chat-only",
                provider_model="chat-only",
                capabilities={"chat", "json"},
            )],
        )
    ])
    policies = PolicyRegistry(profiles={
        "interactive_balanced": PolicyProfile(stages=[
            PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat"})
        ])
    })
    engine = PolicyEngine(providers, policies, "interactive_balanced")
    request = RouterRequest(
        request_id="tool-exact",
        route="chat_completions",
        model="local/chat-only",
        tools=[{"type": "function", "function": {"name": "terminal"}}],
    )

    plan = engine.plan(request)

    assert plan.profile_name == "interactive_balanced"
    assert plan.stages[0].candidates == []


def test_plain_chat_does_not_require_tool_use() -> None:
    providers = ProviderRegistry(providers=[
        ProviderConfig(
            name="local",
            type="lmstudio",
            base_url="http://localhost:1234/v1",
            quota_class="local",
            models=[ModelConfig(
                alias="local/chat-only",
                provider_model="chat-only",
                capabilities={"chat"},
            )],
        )
    ])
    policies = PolicyRegistry(profiles={
        "interactive_balanced": PolicyProfile(stages=[
            PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat"})
        ])
    })
    engine = PolicyEngine(providers, policies, "interactive_balanced")

    plan = engine.plan(RouterRequest(request_id="chat-1", route="chat_completions"))

    assert [c.provider.name for c in plan.stages[0].candidates] == ["local"]

def test_signal_preference_boosts_provider_selection() -> None:
    from auto_router.context import ContextSignal, ContextSnapshot

    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="slow-cloud",
                type="openai_compatible",
                base_url="https://slow.example/v1",
                quota_class="fast_free",
                priority=100,
                models=[ModelConfig(alias="slow/model", provider_model="slow-model", capabilities={"chat"})],
            ),
            ProviderConfig(
                name="fast-cloud",
                type="openai_compatible",
                base_url="https://fast.example/v1",
                quota_class="fast_free",
                priority=90,
                models=[ModelConfig(alias="fast/model", provider_model="fast-model", capabilities={"chat"})],
            ),
        ]
    )
    policies = PolicyRegistry(
        profiles={
            "interactive_balanced": PolicyProfile(
                stages=[PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat"})]
            )
        }
    )
    context = ContextSnapshot(
        providers=[],
        signals=[
            ContextSignal(
                signal_id="provider.slow-cloud.preferred",
                target_type="provider",
                target_id="slow-cloud",
                signal_type="preferred",
                source="sophia",
                strength=2.0,
                detail="Prefer slow-cloud for this workflow",
            )
        ],
    )
    engine = PolicyEngine(providers, policies, "interactive_balanced", context)
    request = RouterRequest(request_id="1", route="chat_completions")

    plan = engine.plan(request)

    assert plan.stages[0].candidates[0].provider.name == "slow-cloud"



def test_blocked_context_provider_is_skipped() -> None:
    from auto_router.context import ContextProvider, ContextSnapshot, ExecutionLane

    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="cloud",
                type="openai_compatible",
                base_url="https://example.com/v1",
                quota_class="fast_free",
                models=[ModelConfig(alias="cloud/model", provider_model="cloud-model", capabilities={"chat"})],
            ),
            ProviderConfig(
                name="local",
                type="lmstudio",
                base_url="http://localhost:1234/v1",
                quota_class="local",
                models=[ModelConfig(alias="local/model", provider_model="local-model", capabilities={"chat"})],
            ),
        ]
    )
    policies = PolicyRegistry(
        profiles={
            "interactive_balanced": PolicyProfile(
                stages=[
                    PolicyStage(
                        purpose=StagePurpose.final,
                        provider_classes=[],
                        required_capabilities={"chat"},
                    )
                ]
            )
        }
    )
    context = ContextSnapshot(
        providers=[
            ContextProvider(
                provider="cloud",
                lane=ExecutionLane.blocked,
                local=False,
                can_use_free_api=False,
                blocked=True,
            ),
            ContextProvider(provider="local", lane=ExecutionLane.local, local=True, can_use_free_api=False),
        ]
    )
    engine = PolicyEngine(providers, policies, "interactive_balanced", context)
    request = RouterRequest(request_id="1", route="chat_completions")

    plan = engine.plan(request)

    assert [candidate.provider.name for candidate in plan.stages[0].candidates] == ["local"]


def test_auto_sophia_model_uses_sophia_realtime_profile() -> None:
    providers = ProviderRegistry(providers=[])
    policies = PolicyRegistry(
        profiles={
            "sophia_realtime": PolicyProfile(stages=[]),
            "interactive_balanced": PolicyProfile(stages=[]),
        }
    )
    engine = PolicyEngine(providers, policies, "interactive_balanced")
    request = RouterRequest(request_id="1", route="chat_completions", model="auto/sophia")

    assert engine.classify_profile(request) == "sophia_realtime"


def test_assistx_task_metadata_uses_backlog_profile() -> None:
    providers = ProviderRegistry(providers=[])
    policies = PolicyRegistry(
        profiles={
            "backlog_burn": PolicyProfile(stages=[]),
            "interactive_balanced": PolicyProfile(stages=[]),
        }
    )
    engine = PolicyEngine(providers, policies, "interactive_balanced")
    request = RouterRequest(
        request_id="1",
        route="chat_completions",
        metadata={"task_id": "assistx-task-1", "assistx_source": True},
    )

    assert engine.classify_profile(request) == "backlog_burn"


def test_auto_backlog_model_uses_backlog_burn_profile() -> None:
    providers = ProviderRegistry(providers=[])
    policies = PolicyRegistry(
        profiles={
            "backlog_burn": PolicyProfile(stages=[]),
            "interactive_balanced": PolicyProfile(stages=[]),
        }
    )
    engine = PolicyEngine(providers, policies, "interactive_balanced")
    request = RouterRequest(request_id="1", route="chat_completions", model="auto/backlog-burn")

    assert engine.classify_profile(request) == "backlog_burn"


def test_private_metadata_forces_local_only_profile_and_candidates() -> None:
    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="cloud",
                type="openai_compatible",
                base_url="https://example.com/v1",
                quota_class="fast_free",
                models=[ModelConfig(alias="cloud/model", provider_model="cloud-model", capabilities={"chat"})],
            ),
            ProviderConfig(
                name="local",
                type="lmstudio",
                base_url="http://localhost:1234/v1",
                quota_class="local",
                models=[ModelConfig(alias="local/model", provider_model="local-model", capabilities={"chat"})],
            ),
        ]
    )
    policies = PolicyRegistry(
        profiles={
            "local_only": PolicyProfile(stages=[PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat"})]),
            "interactive_balanced": PolicyProfile(stages=[PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat"})]),
        }
    )
    engine = PolicyEngine(providers, policies, "interactive_balanced")
    request = RouterRequest(request_id="1", route="chat_completions", metadata={"privacy": "private"})

    plan = engine.plan(request)

    assert plan.profile_name == "local_only"
    assert [candidate.provider.name for candidate in plan.stages[0].candidates] == ["local"]


def test_auto_sophia_keeps_sophia_profile_but_excludes_cloud() -> None:
    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="cloud-fast",
                type="openai_compatible",
                base_url="https://example.com/v1",
                quota_class="fast_free",
                models=[ModelConfig(alias="cloud/fast", provider_model="cloud-fast", capabilities={"chat", "low_latency"})],
            ),
            ProviderConfig(
                name="local-fast",
                type="lmstudio",
                base_url="http://localhost:1234/v1",
                quota_class="local",
                models=[ModelConfig(alias="local/fast", provider_model="local-fast", capabilities={"chat", "low_latency"})],
            ),
        ]
    )
    policies = PolicyRegistry(
        profiles={
            "sophia_realtime": PolicyProfile(stages=[PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat", "low_latency"})]),
            "local_only": PolicyProfile(stages=[PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat"})]),
        }
    )
    engine = PolicyEngine(providers, policies, "local_only")
    request = RouterRequest(request_id="1", route="chat_completions", model="auto/sophia")

    plan = engine.plan(request)

    assert plan.profile_name == "sophia_realtime"
    assert [candidate.provider.name for candidate in plan.stages[0].candidates] == ["local-fast"]


def test_node_capabilities_bias_large_reasoning_to_x1_style_node() -> None:
    from auto_router.context import ContextNode, ContextProvider, ContextSnapshot, ExecutionLane

    providers = ProviderRegistry(
        providers=[
            ProviderConfig(
                name="lmstudio-x1",
                type="lmstudio",
                node_id="x1-370",
                base_url="http://x1:1234/v1",
                quota_class="local",
                priority=100,
                models=[ModelConfig(alias="local/reason", provider_model="reason", capabilities={"chat", "reasoning", "large_context"})],
            ),
            ProviderConfig(
                name="lmstudio-gpu",
                type="lmstudio",
                node_id="deathstar-XPS-8920",
                base_url="http://deathstar:1234/v1",
                quota_class="local",
                priority=100,
                models=[ModelConfig(alias="local/gpu", provider_model="gpu", capabilities={"chat", "reasoning", "large_context"})],
            ),
        ]
    )
    policies = PolicyRegistry(
        profiles={"interactive_balanced": PolicyProfile(stages=[PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat"})])}
    )
    context = ContextSnapshot(
        nodes=[
            ContextNode(node_id="x1-370", capabilities={"large_models", "long_context"}),
            ContextNode(node_id="deathstar-XPS-8920", capabilities={"gpu_accelerated", "fast_inference"}),
        ],
        providers=[
            ContextProvider(provider="lmstudio-x1", lane=ExecutionLane.local, local=True, node_id="x1-370"),
            ContextProvider(provider="lmstudio-gpu", lane=ExecutionLane.local, local=True, node_id="deathstar-XPS-8920"),
        ],
    )
    engine = PolicyEngine(providers, policies, "interactive_balanced", context)

    plan = engine.plan(RouterRequest(request_id="1", route="chat_completions"))

    assert plan.stages[0].candidates[0].provider.name == "lmstudio-x1"


def test_portfolio_management_requests_prefer_xwing() -> None:
    from auto_router.context import ContextSnapshot

    xwing = ProviderConfig(
        name="lmstudio-xwing",
        type="lmstudio",
        node_id="xwing",
        enabled=True,
        base_url="http://xwing.tailcb8954.ts.net:1234/v1",
        priority=90,
    )
    beelink = ProviderConfig(
        name="lmstudio-beelink",
        type="lmstudio",
        node_id="beelink-ryzen-7-mini-pc",
        enabled=True,
        base_url="http://100.85.72.121:1234/v1",
        priority=140,
    )
    model = ModelConfig(alias="local/worker-default", provider_model="vibethinker-3b-hermes", capabilities={"chat"})
    stage = PolicyStage(purpose=StagePurpose.draft, provider_classes=["local"], required_capabilities={"chat"})
    request = RouterRequest(
        request_id="req-1",
        route="chat_completions",
        model="auto/code",
        metadata={"repo_path": "/home/scott/git/portfolio-management"},
        priority=Priority.repo_critical,
    )

    engine = PolicyEngine(
        ProviderRegistry(providers=[xwing, beelink]),
        PolicyRegistry(profiles={}),
        default_profile="code_high_quality",
        context=ContextSnapshot(),
    )

    xwing_score = engine._score(xwing, model, stage, request)
    beelink_score = engine._score(beelink, model, stage, request)

    assert xwing_score < beelink_score


def _real_fleet_engine() -> tuple[PolicyEngine, RouterRequest]:
    config_root = Path(__file__).resolve().parents[1] / "config"
    providers = load_provider_registry(config_root / "providers.yaml")
    policies = load_policy_registry(config_root / "policies.yaml")
    engine = PolicyEngine(providers, policies, default_profile="interactive_balanced")
    request = RouterRequest(request_id="interactive-1", route="chat_completions")
    return engine, request


def test_npu_is_never_first_for_interactive_balanced() -> None:
    engine, request = _real_fleet_engine()

    # Rotate the round-robin counter through several plans: even when auxiliary
    # nodes are due a rotation they must not outrank normal interactive peers.
    for index in range(12):
        plan = engine.plan(request)
        assert plan.profile_name == "interactive_balanced"
        candidates = plan.stages[0].candidates
        assert candidates, f"plan {index} produced no candidates"
        assert candidates[0].provider.name != "npu-xwing-qwen-0.5b"
        for stage in plan.stages:
            if stage.candidates:
                engine.mark_planned_end(engine._owner_str(stage.candidates[0]))


def _priority_engine() -> PolicyEngine:
    def provider(name: str, priority: int) -> ProviderConfig:
        return ProviderConfig(
            name=name,
            type="lmstudio",
            base_url=f"http://{name}:1234/v1",
            quota_class="local",
            priority=priority,
            models=[
                ModelConfig(
                    alias=f"local/{name}",
                    provider_model="shared-model",
                    capabilities={"chat"},
                )
            ],
        )

    providers = ProviderRegistry(
        providers=[provider("preferred", 100), provider("auxiliary", 900)]
    )
    policies = PolicyRegistry(
        profiles={
            "interactive_balanced": PolicyProfile(
                stages=[
                    PolicyStage(
                        purpose=StagePurpose.final,
                        provider_classes=["local"],
                        required_capabilities={"chat"},
                    )
                ]
            )
        }
    )
    return PolicyEngine(providers, policies, "interactive_balanced")


def test_lower_priority_number_beats_higher_priority_number() -> None:
    engine = _priority_engine()
    request = RouterRequest(request_id="priority-1", route="chat_completions")

    for _ in range(6):
        plan = engine.plan(request)
        assert [candidate.provider.name for candidate in plan.stages[0].candidates] == [
            "preferred",
            "auxiliary",
        ]
        for stage in plan.stages:
            if stage.candidates:
                engine.mark_planned_end(engine._owner_str(stage.candidates[0]))


def test_equal_priority_ties_still_rotate() -> None:
    """Round-robin must still balance truly equivalent candidates."""
    engine = _priority_engine()
    # Give both providers the same configured priority by editing the registry.
    for provider_config in engine.providers.providers:
        provider_config.priority = 100
    request = RouterRequest(request_id="rotation-1", route="chat_completions")
    first_picks: set[str] = set()

    for _ in range(6):
        plan = engine.plan(request)
        first_picks.add(plan.stages[0].candidates[0].provider.name)
        for stage in plan.stages:
            if stage.candidates:
                engine.mark_planned_end(engine._owner_str(stage.candidates[0]))

    assert first_picks == {"preferred", "auxiliary"}


def test_mobile_selected_artifact_is_never_substituted_or_sent_to_cloud():
    providers = ProviderRegistry(providers=[
        ProviderConfig(name=name, type="lmstudio" if lane == "local" else "openai_compatible", base_url="http://localhost:1234/v1", quota_class=lane, models=[ModelConfig(alias="same-alias", provider_model=name, artifact_fingerprint=fp, capabilities={"chat", "local_only"})])
        for name, lane, fp in [("replica-a", "local", "sha256:chosen"), ("replica-b", "local", "sha256:chosen"), ("other", "local", "sha256:other"), ("cloud", "fast_free", "sha256:chosen")]
    ])
    policies = PolicyRegistry(profiles={"local_only": PolicyProfile(stages=[PolicyStage(purpose=StagePurpose.final, required_capabilities={"chat"})])})
    engine = PolicyEngine(providers, policies, "local_only")
    metadata = {"assistx_mobile_model_handle": "model:v1:" + "a" * 32, "assistx_artifact_fingerprint": "sha256:chosen"}
    request = RouterRequest(request_id="mobile", route="chat_completions", model="auto/local", metadata=metadata)
    plan = engine.plan(request)
    assert plan.profile_name == "mobile_exact_artifact"
    assert len(plan.stages) == 1 and not plan.stages[0].allow_local_fallback
    assert {c.provider.name for c in plan.stages[0].candidates} == {"replica-a", "replica-b"}
    for invalid in ({**metadata, "assistx_artifact_fingerprint": "sha256:missing"}, {"assistx_mobile_model_handle": metadata["assistx_mobile_model_handle"]}, {**metadata, "assistx_mobile_model_handle": "bad"}):
        assert not engine.plan(request.model_copy(update={"metadata": invalid})).stages[0].candidates
    regular = engine.plan(request.model_copy(update={"metadata": {}}))
    assert "other" in {c.provider.name for c in regular.stages[0].candidates}
