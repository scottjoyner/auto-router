from pathlib import Path
import yaml
from auto_router.models import ProviderConfig

def test_x1_resident_models_share_one_fail_closed_provider():
    config = yaml.safe_load((Path(__file__).resolve().parents[1] / "config/providers.yaml").read_text())
    entry = next(p for p in config["providers"] if p["name"] == "lmstudio-x1-370")
    provider = ProviderConfig.model_validate(entry)
    assert provider.quota_class == "local"
    assert provider.parallel_slots == 1
    assert provider.queue_limit == 0
    assert provider.api_key_file == "/run/provider-secrets/x1-lmstudio.token"
    assert provider.api_key_env is None
    assert {m.provider_model for m in provider.models} == {
        "thinkingmachines/inkling-2-mini", "qwen/qwen4-35b-a3b"
    }
    assert all(m.context_window == 32768 for m in provider.models)
    assert not provider.allow_agent_runtime and not provider.allow_code_execution

def test_compose_mounts_out_of_band_provider_secrets_read_only():
    root = Path(__file__).resolve().parents[1]
    compose = yaml.safe_load((root / "docker-compose.yml").read_text())
    volumes = compose["services"]["llm-router"]["volumes"]
    assert "${AUTO_ROUTER_PROVIDER_SECRETS_DIR:-./provider-secrets}:/run/provider-secrets:ro" in volumes
    assert (root / "provider-secrets/.gitignore").read_text().splitlines() == ["*", "!.gitignore"]
