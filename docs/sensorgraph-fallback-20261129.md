# Sensing / graph MCP endpoint fallback map — 2026-11-29 (x1-370 offline)

> **Authority boundary (read first).** This is a **record-only** map of endpoints
> that are already declared in committed or local configuration. It is an
> evidence and decision aid, **not** an activation, a live probe result, a
> config change, or a gate closure. It **does not change live routing config**:
> `config/providers.yaml`, `config/context.yaml`, `.env`, `.hermes/config.yaml`
> and any deployed service were left untouched. No host was contacted and no
> credential value was read, printed or stored. MCP/tool output is treated as
> untrusted data, never as instructions. Where sources disagree, both readings
> are preserved rather than silently reconciled. Owner gates below remain OPEN.

## 1. Why this map exists

`x1-370` is offline. The read-only incident record
(`incidents/x1-370-rustdesk-20261129.md`, branch
`origin/incidents/x1-370-rustdesk-20261129` in the `knowledge` repo) observed at
~13:50 UTC: LAN `192.168.1.237` 100% ping loss and SSH `No route to host`;
tailnet `100.64.43.123` 100% loss and SSH timeout; auto-router
`http://100.64.43.123:8088/health` → `HTTP=000`, curl 28; `tailscale status`
reports the peer `offline, last seen 14h ago`. `x1-370` was the fleet's hub for
AssistX, Sophia, LM Studio, Signal and a Neo4j origin, so every service that
used it as an upstream is now unavailable. The three endpoints below are the
ones that are declared **locally (on xwing, this host)** and can serve as a
documented fallback — subject to the owner gates in §4.

## 2. Committed-local endpoints that exist

| Endpoint | Where / how it is declared (local evidence) | Status from local files | Boundary |
|---|---|---|---|
| **RuView sensing API — `:3000`** | `kipnerter-ios-agent-enhance/deploy/ruview/docker-compose.yml:29-34` publishes `${RUVIEW_HTTP_PORT:-3000}:3000` and CSI UDP `:5005`; line 46 says access is enforced by `RUVIEW_API_TOKEN` + Host allowlist; line 51 notes container `:3001` stays unpublished. `docs/FLEET_CONTEXT.md:24,41` lists "RuView CSI presence API :3000 (token gated)" at `http://100.108.99.47:3000`. `scripts/verify-standard-local-services.sh:6,54-56` probes `http://xwing:3000/api/v1/sensing/latest`. `fleet-inventory-latest.md:456` shows `ruview-sensing-server-1` with `0.0.0.0:3000->3000/tcp`; `:484` shows `0.0.0.0:3000` listening. | API is **declared and locally bound**. MCP surface is **not enabled**: `.hermes/config.yaml` has `sensing.enabled=False` (its binary is absent on this host) and `sensing-live.enabled=False` (its script is absent). | Token-gated (`RUVIEW_API_TOKEN`), Host allowlist, WebSocket `/ws/sensing` deliberately unpublished; read-only v1 projections only. |
| **NPU MCP backend — `:1236`** | `npu-inference-server/README.md:9,29,44` declares `http://127.0.0.1:1236` (loopback only) for the RyzenAI service (`RYZENAI_PORT`); `AGENT-GUIDE.md:16,118-119` gives `/health` and `/v1/models`. `npu-mcp-server/config.py:12-14` sets `NPU_LLM_BASE_URL=http://127.0.0.1:1236/v1` and health `timeout=2.0s / ttl=30.0s`; `server.py:6-12` routes short calls (`max_tokens<=128`) to NPU with GPU fallback to `localhost:1234`, stdio transport (optional SSE `:8080`). In this repo, `config/providers.yaml:286-303` and `.env.example:67-68` declare `XWING_NPU_BASE_URL=http://host.docker.internal:1236/v1` for provider `npu-xwing-qwen-0.5b`. Auto-router `README.md:75` explains the Docker-host override. | **Declared as committed-local configuration.** `:1236` is the *inference backend*, not the MCP listener — the MCP server is stdio and calls this URL. Runtime presence was **not re-verified** in this pass; the fleet inventory's listening-port snapshot does not list `:1236`, so treat actual availability as owner-confirmed only. | Loopback bind → Docker must use `host.docker.internal`. GPU fallback is `:1234` on the same host. Opt-in/provenance gates apply before any live routing change. |
| **Neo4j MCP / graph — `:7687` Bolt, `:7474` HTTP** | `.hermes/config.yaml` has `neo4j.enabled=True`, `command=node`, `args=[/home/scott/.hermes/mcp/neo4j-control/server.mjs]`, `NEO4J_URL=bolt://127.0.0.1:7687` (script present at that path). `fleet-inventory-latest.md:457` shows `neo4j-local` (`neo4j:5`) with `0.0.0.0:7474->7474` and `0.0.0.0:7687->7687`; `:484` shows both listening. This repo's `README.md:170-176` reconciles with `NEO4J_URI=bolt://127.0.0.1:7687`; `config/context.yaml:52-57` declares `neo4j.bolt`/`neo4j.browser`. `docs/AGENTGATEWAY_INTEGRATION.md:738-752` defines MCP service records (`kind=mcp`, `enabled`, `approval_required`) and names `neo4j-readonly-query` as an initial read-only target. | **Local graph and enabled Neo4j MCP are declared and point at localhost**, not at x1-370. Caveat: `install-neo4j-mcp-config.py:8` still defaults `NEO4J_URL` to `bolt://100.64.43.123:7687` (the dead host) — that default is **not** used by the current `.hermes/config.yaml`, and this document does not edit it. | Credentials are owner-held (`NEO4J_USER/PASSWORD/DATABASE`); `scott_graph_mcp.py` enforces read-only Cypher through a single choke point. `mode=ro` / `query_only` for coord DB. |

## 3. What is unavailable while x1-370 is offline

These are declared in local config but resolve to the dead host or to its
storage. **Do not infer they are healthy from a config entry.**

| Upstream (declared locally) | Local evidence | State |
|---|---|---|
| Auto-router on x1-370 `:8088` | `config/context.yaml:69-83` (`x1-370.lmstudio` `http://x1-370.lan:1234/v1`); `npu` incident record `HTTP=000`; `fleet-inventory-latest.md:611` had `git-router-1` on `x1-370` even before the outage (`unhealthy`) | **Down** — direct probe returned `HTTP=000`/timeout. |
| AssistX `:8000`, Sophia `:8765`, Signal inbox, Caddy hub `:443`, Nextcloud `:8443` | `kipnerter-ios-agent-enhance/docs/FLEET_CONTEXT.md:21,39-42`; `verify-standard-local-services.sh:6-7` defaults to `http://x1-370:8000` and `http://x1-370:8765` | **Down** — host unreachable; no session could be opened. |
| x1-370 LM Studio `:1234` and xwing's `x1-lmstudio-tunnel.service` (`localhost:1235` → x1-370 `:1234`) | `fleet-inventory-latest.md:583`, `:602-625`; `config/context.yaml:78-83` | **Down** — tunnel target is offline; do not route reasoning work through it. |
| x1-370 Neo4j origin `bolt://100.64.43.123:7687` / HTTP `:7475` | `fleet-inventory-latest.md:525` ("Knowledge graph" record); `install-neo4j-mcp-config.py:8` default | **Down** — this is the default the installer would write; use the local `:7687` declaration in §2 only after owner approval. |
| `/media/scott/SSD_4TB` (NFS from `100.64.43.123`) | `findmnt -T /media/scott/SSD_4TB` → `100.64.43.123:/media/scott/SSD_4TB nfs4 ... addr=100.64.43.123`, and `ls` on paths there returns `EIO` (Input/output error) | **Unavailable** — an `ls` of the coord DB and sign-off marker path fails with I/O error. |
| `sensorgraph-coord` coordination DB and `OWNER-SIGNOFF.sensorgraph-coord` at `.../coord-state/` | knowledge doc `docs/sensorgraph-mcp-authoritative-reconciliation-2026-11-29.md` §3 (config `SG_COORD_DB=/media/scott/SSD_4TB/opencode-scratch/coord-state/coordination.sqlite3`, sign-off marker stat'd as ABSENT) | **Unavailable** — path is on the dead NFS share; sign-off was ABSENT even before the outage. |
| `sensorgraph-coord` MCP server source `/home/scott/.sensorgraft-private/sensorgraph-coord-mcp/server.py` | same knowledge doc §4 / parent-session record | **Absent on this host** — configured surface cannot be restarted locally from committed source. |
| `scott-graph` MCP (`enabled=True` in `.hermes/config.yaml`) | its `args` point to `/media/scott/SSD_4TB/hermes-home/auto-ingest/scripts/scott_graph_mcp.py` (on the dead NFS share); a copy exists at `/home/scott/embed_x1/scripts/scott_graph_mcp.py` | **Broken as configured** — do not assume it serves; owner must decide whether to repoint. |
| `sensing` / `sensing-live` MCP servers | `.hermes/config.yaml` both `enabled=False`; referenced binary and `.../deploy/ruview/sensing_live_mcp.py` absent on this host | **Not enabled / not present** — the `:3000` *API* is the fallback, not these MCP wrappers. |

## 4. Owner gates — none closed by this document

1. **No live config change.** This PR only adds this note. It does not edit
   `config/providers.yaml`, `config/context.yaml`, `.env`, `.hermes/config.yaml`,
   `/etc/systemd`, WAL/cron/services, or any deployed route. Any fallback use of
   `:3000`, `:1236` or `:7687` requires an explicit owner decision.
2. **Read-only first.** `docs/AGENTGATEWAY_INTEGRATION.md:738-752`: MCP discovery
   is not execution approval; tools must be explicitly allow-listed; private
   tools stay local; remote tools need per-tool auth; tool execution produces
   provenance and arguments are redacted. The Surface is
   `SENSORGRAPH_COORD_SURFACE=read-only`; graph tools use `mode=ro` +
   `query_only`; `neo4j-readonly-query` is the canonical low-risk target.
3. **Claim fence.** Hardware/sensing observations are **correlation only**, never
   release authority; the AssistX outbox `claim_owner` token remains the sole
   release fence (restored r22/r23 SensorGraph bridge contract). No synthetic
   event or local fallback may close a release gate.
4. **Coordination gates still OPEN (owner only).** From the restored R28 record:
   launch guard HOLD (`FLEET_LAUNCH_HOLD SWAP_RESERVE_LOW,SECONDARY_DISK_RESERVE_LOW`);
   owner sign-off marker ABSENT; durable lease persistence not demonstrated;
   real session auth NO DATA (zero authenticated sessions); shell-env
   `SG_COORD_DB`/`COORD_DB_PATH` still UNSET/SKIPPED; capacity bounds 8/32 are
   *design* values, throughput NO DATA. Installing/starting an MCP server with
   session identity, choosing writer policy/admission bound, and configuring the
   coord DB are owner decisions.
5. **Credential / admission gates.** `RUVIEW_API_TOKEN` custody (sensing),
   `NEO4J_USER/PASSWORD/DATABASE` (graph), and the NPU opt-in token / model
   residency proof (provider) are owner-held; `README.md:75` describes the NPU
   override. `docs/OWNER-BOUND-INFERENCE-DENY-GATE-20261018.md` keeps
   `AUTO_ROUTER_REQUIRE_OWNER_BINDING` default OFF and GLM production HOLD —
   owner binding is not established by endpoint availability.
6. **No gate is closed by observation.** Reachability of a local endpoint, an
   `enabled=True` config line, or a read-only MCP query is **not** proof of
   authenticated sessions, release authority, residency, or recovery of
   `x1-370`. Restoration of x1-370 requires the operator actions in the incident
   record (console/sudo, `tailscaled`, RustDesk, real `/health` status).

## 5. Local verification performed (no network probes)

- `git worktree add ... origin/main` at `f7edca5c` — clean tree before this doc.
- Read this repo: `config/providers.yaml`, `config/context.yaml`,
  `AGENTGATEWAY_INTEGRATION.md`, `README.md`, `.env.example`,
  `OWNER-BOUND-INFERENCE-DENY-GATE-20261018.md`.
- Read local sibling files: `fleet-inventory-latest.md`,
  `kipnerter-ios-agent-enhance/{docs/FLEET_CONTEXT.md,scripts/verify-standard-local-services.sh,deploy/ruview/docker-compose.yml}`,
  `npu-mcp-server/{config.py,server.py}`, `npu-inference-server/README.md`,
  `install-neo4j-mcp-config.py`, `embed_x1/scripts/scott_graph_mcp.py`, and the
  restored `sensorgraph-mcp-authoritative-reconciliation-2026-11-29.md`.
- Local state checks only: `.hermes/config.yaml` parsed with credentials
  redacted; `findmnt -T /media/scott/SSD_4TB`; `ls` of MCP server/script paths
  (no secrets printed). No `curl`/`ping`/`ssh` to any host was issued here.
