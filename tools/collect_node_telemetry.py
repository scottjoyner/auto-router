"""One-shot operator-run collector; SSH host keys must already be trusted."""
import concurrent.futures
import json
import os
import re
import shlex
from pathlib import Path
import subprocess
import sys
import tempfile
import time

def load_inventory(path):
    raw=json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw,dict) or not raw:
        raise ValueError("inventory must be a nonempty node mapping")
    nodes={}
    for node,spec in raw.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*",node):
            raise ValueError("invalid node identity")
        if not isinstance(spec,dict) or set(spec)!={"ssh_host","gpu_pci"}:
            raise ValueError("invalid inventory row")
        host,pci=spec["ssh_host"],spec["gpu_pci"]
        if host is not None and (not isinstance(host,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*",host)):
            raise ValueError("invalid SSH host alias")
        if pci is not None and (not isinstance(pci,str) or not re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]",pci)):
            raise ValueError("invalid GPU PCI identity")
        nodes[node]=(host,pci)
    return nodes

PROBE=r"""
from pathlib import Path
import json,sys
d={}
for line in Path('/proc/meminfo').read_text().splitlines():
 k,v=line.split(':',1)
 if k in ('MemAvailable','SwapTotal','SwapFree'):d[k]=int(v.split()[0])//1024
p=sys.argv[1]
r=dict(available_mib=d['MemAvailable'],swap_total_mib=d['SwapTotal'],swap_free_mib=d['SwapFree'],gpu_required=bool(p),gpu_healthy=None,gpu_temp_c=None)
if p:
 dev=Path('/sys/bus/pci/devices')/p
 try:
  status=(dev/'power/runtime_status').read_text().strip()
  busy=int((dev/'gpu_busy_percent').read_text().strip())
  r['gpu_healthy']=status=='active' and 0<=busy<=100
  temps=[int(x.read_text())/1000 for x in dev.glob('hwmon/hwmon*/temp1_input')]
  r['gpu_temp_c']=max(temps) if temps else None
 except (OSError,ValueError):r['gpu_healthy']=False
print(json.dumps(r))
"""
def collect(node, spec):
 host,pci=spec
 cmd=['python3','-',pci or '']
 if host:
  # use a literal quoted argument for CPU-only case on remote shell
  cmd=['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=4',host,'python3 - '+shlex.quote(pci or '')]
 try:
  p=subprocess.run(cmd,input=PROBE,text=True,capture_output=True,timeout=8,check=True)
  return node,json.loads(p.stdout)
 except (subprocess.SubprocessError,ValueError,OSError):
  return node,None

def main(target, nodes):
 started=time.time()
 with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
  values=dict(ex.map(lambda item:collect(*item),nodes.items()))
 doc={'schema_version':'1','sampled_at':started,'nodes':{k:v for k,v in values.items() if v is not None}}
 # Same filesystem rename; file is private to the operator.
 with tempfile.NamedTemporaryFile(mode='w',dir=target.parent,delete=False) as f:
  json.dump(doc,f,indent=2);f.write('\n');f.flush();os.fsync(f.fileno());tmp=Path(f.name)
 try:os.replace(tmp,target)
 finally:tmp.unlink(missing_ok=True)
 print('observed',len(doc['nodes']),'missing',[k for k,v in values.items() if v is None])

if __name__=='__main__':
 if len(sys.argv)!=3:raise SystemExit('usage: collect_node_telemetry.py SNAPSHOT INVENTORY')
 main(Path(sys.argv[1]),load_inventory(sys.argv[2]))
