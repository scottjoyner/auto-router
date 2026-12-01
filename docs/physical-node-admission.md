# Physical-node admission and resource telemetry (opt-in)

The strict-offline router can share a process-local owner ceiling across runtime
generations. It does not grant execution authority or replace signed projections,
executor claims, runtime-level admission, or the existing retired-runtime drain.

Set AUTO_ROUTER_PHYSICAL_NODE_BUDGET_FILE to an operator-controlled JSON file:
```json
{"schema_version":"1","limits":{"compute-node":1,"nas-node":0}}
```
Use exact canonical node IDs from authenticated projections. Unknown nodes deny.
When AUTO_ROUTER_NODE_TELEMETRY_FILE is also set, the ceiling becomes adaptive;
missing, expired, malformed or failed reads withhold new requests. Existing
leases drain. Both environment variables are optional for backward compatibility.

Run the read-only collector with a protected inventory and snapshot path:
```
python3 tools/collect_node_telemetry.py /protected/snapshot.json /protected/inventory.json
```
Example inventory:
```json
{"compute-node":{"ssh_host":"compute-host","gpu_pci":"0000:01:00.0"}}
```
A null ssh_host means local collection; null gpu_pci means CPU-only evidence.
SSH uses pre-established host keys, batch mode and bounded timeouts. Keep these
files and their parent directory writable only by the authorized collector or
operator; expose the snapshot read-only to the router. The snapshot is replaced
atomically. A deployment needs a supervised collector interval shorter than
the 90-second expiry. Do not use CPU-only evidence to approve a GPU lane.
The current node-level policy does not partition independent accelerators or
track external dispatchers, multiple router processes, or direct endpoint calls.
A single router process and trusted local files are required for this candidate.

No live inventory, credentials, deployment changes, or production activation
are included in this change. Initial thresholds require hardware qualification.
