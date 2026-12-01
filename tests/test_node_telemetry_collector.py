import importlib.util
import json
from pathlib import Path
import pytest

spec=importlib.util.spec_from_file_location("collector",Path(__file__).parents[1]/"tools/collect_node_telemetry.py")
collector=importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)

def test_inventory_exact_host_binding(tmp_path):
    p=tmp_path/"inventory.json"
    p.write_text(json.dumps({"node-a":{"ssh_host":"node-a.lan","gpu_pci":"0000:01:00.0"},"node-b":{"ssh_host":None,"gpu_pci":None}}))
    assert collector.load_inventory(p)=={"node-a":("node-a.lan","0000:01:00.0"),"node-b":(None,None)}

@pytest.mark.parametrize("host,pci",[("-oProxyCommand=x",None),("node;id",None),("node","../../etc"),("node","0000:01:00.9")])
def test_invalid_inventory_arguments(tmp_path,host,pci):
    p=tmp_path/"inventory.json"
    p.write_text(json.dumps({"node":{"ssh_host":host,"gpu_pci":pci}}))
    with pytest.raises(ValueError):collector.load_inventory(p)
