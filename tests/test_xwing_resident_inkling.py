from pathlib import Path
import yaml
from auto_router.models import ProviderConfig

def test_xwing_exact_resident_inkling_is_separate_from_x1():
    root=Path(__file__).resolve().parents[1]
    rows=yaml.safe_load((root/"config/providers.yaml").read_text())["providers"]
    x=ProviderConfig.model_validate(next(p for p in rows if p["name"]=="lmstudio-xwing"))
    assert x.node_id=="xwing" and x.quota_class=="local"
    assert x.parallel_slots==1 and x.queue_limit==0
    assert not x.allow_agent_runtime and not x.allow_code_execution
    assert len(x.models)==1
    assert x.models[0].alias=="local/xwing-inkling-2-mini"
    assert x.models[0].provider_model=="thinkingmachines/inkling-2-mini"
    assert x.models[0].context_window==32768
    other=next(p for p in rows if p["name"]=="lmstudio-x1-370")
    assert all(m["alias"]!=x.models[0].alias for m in other["models"])
