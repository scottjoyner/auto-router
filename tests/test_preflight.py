from types import SimpleNamespace

from auto_router.config import PolicyRegistry, ProviderRegistry
from auto_router.context import ContextService, ContextSnapshot
from auto_router.models import ModelConfig, PolicyProfile, PolicyStage, ProviderConfig, StagePurpose
from auto_router.preflight import build_preflight_report
from auto_router.settings import Settings


class EmptyOutbox:
    def summary(self):
        return {"pending": 0, "retry": 0, "delivered": 0, "dead_letter": 0, "total": 0}


class DeadLetterOutbox:
    def summary(self):
        return {"pending": 0, "retry": 0, "delivered": 0, "dead_letter": 1, "total": 1}


class ModelRegistry:
    def summary(self):
        return {"providers": 1, "ok": 1, "error": 0, "models": 3, "stale": 0}


def _providers(local: bool = True) -> ProviderRegistry:
    providers = []
    if local:
        providers.append(
            ProviderConfig(
                name="lmstudio-local",
                type="lmstudio",
                base_url="http://localhost:1234/v1",
                quota_class="local",
                models=[ModelConfig(alias="local/model", provider_model="local/model")],
            )
        )
    providers.append(
        ProviderConfig(
            name="cerebras",
            type="openai_compatible",
            base_url="https://api.cerebras.ai/v1",
            quota_class="fast_free",
            models=[ModelConfig(alias="cerebras/flash", provider_model="gpt-oss-120b")],
        )
    )
    return ProviderRegistry(providers=providers)


def _policies() -> PolicyRegistry:
    stage = PolicyStage(purpose=StagePurpose.draft, provider_classes=["fast_free"])
    return PolicyRegistry(
        profiles={
            "backlog_burn": PolicyProfile(description="backlog", stages=[stage]),
            "flash_start_planner": PolicyProfile(description="flash", stages=[stage]),
            "sophia_realtime": PolicyProfile(description="sophia", stages=[stage]),
        }
    )


def _state() -> SimpleNamespace:
    return SimpleNamespace(
        providers=_providers(),
        policies=_policies(),
        agents=SimpleNamespace(workers=[]),
        context=ContextSnapshot(
            revision="rev",
            source="assistx",
            providers=[],
            nodes=[],
            services=[
                ContextService(
                    service_id="router", name="Router", url="http://localhost:8088", status="online"
                )
            ],
        ),
        model_registry=ModelRegistry(),
        event_outbox=EmptyOutbox(),
        cli_discovery=[{"name": "gemini-cli", "installed": True, "runnable": True}],
    )


def test_preflight_ready_when_production_basics_present() -> None:
    report = build_preflight_report(
        _state(),
        Settings(
            log_prompts=False,
            context_config="http://assistx:8000/api/router/context-projection",
            assistx_tasks_url="http://assistx:8000/api/router/backlog-candidates",
            assistx_event_sink_url="http://assistx:8000/api/events",
        ),
    )

    assert report["status"] == "ready"
    assert report["summary"]["failed"] == 0


def test_preflight_fails_when_prompt_logging_enabled() -> None:
    report = build_preflight_report(_state(), Settings(log_prompts=True))

    assert report["status"] == "not_ready"
    prompt_check = next(check for check in report["checks"] if check["name"] == "prompt_logging")
    assert prompt_check["status"] == "fail"


def test_preflight_warns_on_no_local_provider_and_dead_letter() -> None:
    state = _state()
    state.providers = _providers(local=False)
    state.event_outbox = DeadLetterOutbox()

    report = build_preflight_report(state, Settings(log_prompts=False))

    assert report["summary"]["warned"] >= 2
    provider_check = next(check for check in report["checks"] if check["name"] == "providers")
    outbox_check = next(check for check in report["checks"] if check["name"] == "outbox")
    assert provider_check["status"] == "warn"
    assert outbox_check["status"] == "warn"


def test_preflight_warns_when_assistx_projection_falls_back() -> None:
    state = _state()
    state.context.metadata["projection_status"] = "bootstrap_fallback"
    state.context.metadata["projection_error"] = "projection unavailable"

    report = build_preflight_report(
        state,
        Settings(
            log_prompts=False,
            context_config="http://assistx:8000/api/router/context-projection",
            assistx_tasks_url="http://assistx:8000/api/router/backlog-candidates",
            assistx_event_sink_url="http://assistx:8000/api/events",
        ),
    )

    context_check = next(check for check in report["checks"] if check["name"] == "context")
    assert context_check["status"] == "warn"
    assert context_check["details"]["projection_status"] == "bootstrap_fallback"
    assert context_check["details"]["projection_degraded"] is True


def test_preflight_does_not_claim_generation_or_execution_from_inventory() -> None:
    report = build_preflight_report(_state(), Settings(log_prompts=False))
    check = next(check for check in report["checks"] if check["name"] == "model_registry")
    assert check["status"] == "pass"
    assert check["details"]["evidence_scope"] == "catalog_inventory_only"
    assert check["details"]["generation_verified"] is False
    assert check["details"]["execution_authorized"] is False


def test_preflight_warns_for_stale_or_failed_observations() -> None:
    state = _state()
    state.model_registry = SimpleNamespace(
        summary=lambda: {
            "providers": 4,
            "ok": 3,
            "error": 1,
            "models": 5,
            "stale": 2,
            "stale_providers": ["old-a", "old-b"],
            "error_providers": ["failed"],
        }
    )
    report = build_preflight_report(state, Settings(log_prompts=False))
    check = next(check for check in report["checks"] if check["name"] == "model_registry")
    assert check["status"] == "warn"
    assert check["details"]["stale_providers"] == ["old-a", "old-b"]
    assert check["details"]["generation_verified"] is False


def test_preflight_rejects_all_stale_or_failed_inventory() -> None:
    for summary in (
        {"providers": 2, "ok": 2, "error": 0, "models": 4, "stale": 2},
        {"providers": 2, "ok": 0, "error": 2, "models": 4, "stale": 0},
        {"providers": 2, "ok": 2, "error": 0, "models": 0, "stale": 0},
    ):
        state = _state()
        state.model_registry = SimpleNamespace(summary=lambda summary=summary: summary)
        report = build_preflight_report(state, Settings(log_prompts=False))
        assert report["status"] == "not_ready"
        check = next(check for check in report["checks"] if check["name"] == "model_registry")
        assert check["status"] == "fail"


def _key_check(report):
    return next(
        check for check in report["checks"] if check["name"] == "inference_verification_keys"
    )


def test_preflight_refuses_disabled_executor_auth(monkeypatch):
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_AUTH_REQUIRED", "false")
    report = build_preflight_report(_state(), Settings(log_prompts=False))
    assert report["status"] == "not_ready"
    assert _key_check(report)["status"] == "fail"


def test_preflight_rejects_placeholder_key_files(monkeypatch):
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTO_ROUTER_RUNTIME_PROJECTION_URL", "http://example.invalid/projection")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_VERIFY_KEY_FILE", "/dev/null")
    monkeypatch.setenv("AUTO_ROUTER_RUNTIME_PROJECTION_VERIFY_KEY_FILE", "/dev/null")
    report = build_preflight_report(_state(), Settings(log_prompts=False))
    check = _key_check(report)
    assert report["status"] == "not_ready"
    assert check["details"]["executor_key"]["status"] == "invalid_file"
    assert check["details"]["projection_key"]["status"] == "invalid_file"


def test_preflight_accepts_only_public_ed25519_key_evidence(monkeypatch, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate().public_key()
    path = tmp_path / "public.pem"
    path.write_bytes(
        key.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTO_ROUTER_RUNTIME_PROJECTION_URL", "http://example.invalid/projection")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_VERIFY_KEY_FILE", str(path))
    monkeypatch.setenv("AUTO_ROUTER_RUNTIME_PROJECTION_VERIFY_KEY_FILE", str(path))
    check = _key_check(build_preflight_report(_state(), Settings(log_prompts=False)))
    assert check["status"] == "pass"
    assert (
        check["details"]["executor_key"]["public_sha256"]
        == check["details"]["projection_key"]["public_sha256"]
    )
    assert check["details"]["signer_custody_verified"] is False
    assert check["details"]["execution_authorized"] is False
    assert str(path) not in str(check)
    assert "BEGIN PUBLIC KEY" not in str(check)


def test_preflight_rejects_fifo_without_blocking(monkeypatch, tmp_path):
    import os

    path = tmp_path / "fifo"
    os.mkfifo(path)
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTO_ROUTER_RUNTIME_PROJECTION_URL", "http://example.invalid/projection")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_VERIFY_KEY_FILE", str(path))
    check = _key_check(build_preflight_report(_state(), Settings(log_prompts=False)))
    assert check["status"] == "fail"
    assert check["details"]["executor_key"]["status"] == "invalid_file"
