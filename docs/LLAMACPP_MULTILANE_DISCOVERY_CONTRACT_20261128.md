# llama.cpp multi-lane discovery contract — static recheck (2026-11-28)

Docs-only note. Guard `FLEET_LAUNCH_HOLD SWAP_RESERVE_LOW,IO_PRESSURE,MEMORY_PRESSURE`.
No builds, test execution, services, network probes, fleet commands, coord writes,
resets, gate changes, or production changes in this slice. Static read + static
checks only. No live fleet observation was collected for this note.

## Contract recorded from source (FACT — static read)

### Native llama.cpp evidence — `src/auto_router/llamacpp_residency_evidence.py`

- `probe(base_url, expected_model="", client=None)` issues only GET `/props` and
  GET `/v1/models`, `follow_redirects=False`; an internally owned client uses
  `timeout=3`, `follow_redirects=False`, `trust_env=False` (no inherited proxies).
- `_private_base(url)` accepts only `http`/`https`, no URL credentials, no query
  or fragment, path limited to `""`, `/`, `/v1`, and an explicit positive port.
  The host must be `localhost` or a numeric IP in `127.0.0.0/8`, `10.0.0.0/8`,
  `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `::1/128`, `fc00::/7`.
  Public DNS names, link-local (incl. cloud metadata), and Tailscale MagicDNS
  names are rejected *before* any GET. Invalid input raises `ValueError`.
- Each response body is capped at `MAX_JSON_BYTES = 256 * 1024`; non-200,
  oversized, or non-JSON responses fail closed.
- `native_runtime_residency_candidate` becomes true only when both endpoints
  return HTTP 200 objects, `model_path` is a nonblank string (**presence only,
  never printed**), `model_alias` is a nonblank string of at most 1024 chars that
  equals the single ID in `data`, `is_sleeping` is explicitly `False`, and
  `total_slots` is an `int` in `1..1024`.
- The alias is returned only as `reported_alias_sha256`; no path, alias text, or
  credential appears in the result. An optional `expected_model` is compared by
  strict equality in a separate field.
- Always present and fail-closed: `chat_capability_attested=False`,
  `weight_artifact_attested=False`, `signed_runtime_admission="NOT_CHECKED"`,
  `authorizes_dispatch=False` regardless of probe outcome.
- CLI `scripts/probe_llamacpp_residency.py --url ... [--expected-model ...]`
  returns exit 3 with `status="hold-invalid-endpoint"` on rejected endpoints and
  exit 0 for a report only — exit 0 is not admission or readiness.

### Multi-lane discovery — `scripts/discover_fleet_models.py`

- `strict_native_loaded_model_counts(nodes)` is computed over injected `NodeInfo`
  rows: offline nodes are skipped; an online node that is not
  `inventory_authoritative` increments `online_non_authoritative_lanes`; for
  authoritative nodes it counts string-model set intersections as
  `native_loaded_exact_configured_ids` and set differences as
  `native_loaded_unmatched_ids`. No alias inference, no slot promotion.
- `nodes` is one row per configured provider lane. `node_count` and
  `online_nodes` remain lane counts for backward compatibility;
  `physical_node_count`, `online_physical_nodes`, and
  `authoritative_physical_nodes` dedupe by `node.name`.
- `status` is `offline` / `degraded` / `healthy`. Summary note states that exact
  native loaded-model ID matches are **NOT** signed runtime admission.
  Threshold failures return 2/3/5/6; configuration error returns 4.
- `/v1/models` visibility is catalog only, never residency or dispatch
  permission (see `docs/FLEET_MULTILANE_DISCOVERY_20261102.md` and
  `docs/LLAMACPP_NATIVE_RUNTIME_EVIDENCE_20261102.md`). The Neo4j writer rejects
  duplicate physical node rows before any DB access, so multi-lane probe output
  is diagnostic-only until a reviewed lane-aware reconciliation exists.

### Fleet health plan — `src/auto_router/fleet_health.py`

- `build_health_plan(network_map, value_matrix, runtime_samples)` derives
  incidents from injected data only (time-stamped `generated_at` is the sole
  non-input-derived value). `automatic_detection=True`,
  `automatic_quarantine=False`; incidents sort by severity, node, incident type.

## Verification performed (2026-11-28)

- Static read of the source files named above plus the existing hermetic tests
  `tests/test_llamacpp_residency_evidence.py`,
  `tests/test_discover_fleet_models_identity.py`, and `tests/test_fleet_health.py`.
  Those tests were read, **not executed** (test execution is out of scope).
- `git diff --check` clean on this docs-only commit; file read back after write.
- `py_compile`: not applicable — no Python source was edited.

## Live lane status — NO_DATA (2026-11-28)

- Live llama.cpp lane residency, reachability, model IDs, slot counts, and
  lane health for this date: **NO_DATA**. Nothing was probed under the hold.
- The 2026-11-02 counts in the two existing dated docs are historical operator
  observations and were **not** re-verified here. NO_DATA does not mean up, down,
  admitted, or rejected; do not extrapolate current fleet state from them.
- Production NO-GO is unchanged: signed admission, independent artifact/
  capability checks, verified ownership, and claim/task fencing remain required
  before any dispatch. This note adds no authority and changes no configuration.
