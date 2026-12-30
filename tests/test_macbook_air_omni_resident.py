from pathlib import Path
import yaml
from auto_router.models import ProviderConfig

def test_macbook_air_exact_resident_omni_model():
    config = yaml.safe_load((Path(__file__).resolve().parents[1] / "config/providers.yaml").read_text())
    entry = next(p for p in config["providers"] if p["name"] == "lmstudio-scotts-macbook-air")
    p = ProviderConfig.model_validate(entry)
    assert p.quota_class == "local"
    assert p.parallel_slots == 1 and p.queue_limit == 0
    assert not p.allow_agent_runtime and not p.allow_code_execution
    assert len(p.models) == 1
    m = p.models[0]
    assert m.provider_model == "lfm3-omni-2b"
    assert m.alias == "local/macbook-air-lfm3-omni-2b"
    assert m.context_window == 4096
