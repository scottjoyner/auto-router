# Operator-positive lifespan gate — verification contract

**2026-11-29.** Base commit `69068a9` ("release(router): verify real
operator-positive lifespan before attested image", PR #144). Read-only docs
companion to the `agent/repo5-executor-fence-20261129` review branch.
**No deploy, no credential rotation, no registry/image load, no production
change.** Grounded in `.github/workflows/router-attested-review.yml` and the
modules named below; see also `ROUTER_OFFLINE_IMAGE_CUSTODY.md`.

## Why this note

PR #144 added a "Real strict-offline lifespan and synthetic operator
positive/negative" step to `router-attested-review.yml`. The preceding isolated
smoke deliberately skips ASGI lifespan and only checks 401/403 on admin paths,
so a 401/403-only artifact could masquerade as a working authorized admin API.
The added step closes that gap by initializing real state in a nonroot,
read-only, network-none OCI and exercising a synthetic operator credential.
This note records the contract that step enforces so a reviewer can separate
*what was proven* from *what was only asserted*.

## Verification contract (as implemented)

Container: `--network none --read-only --cap-drop ALL --user 65534:65534`,
private `/tmp` tmpfs, `AUTO_ROUTER_STRICT_OFFLINE=true`, a private SQLite
**file** under `/tmp` (not `:memory:` — separate connections would have
separate schemas and falsely fail startup), `AUTO_ROUTER_MEMORY_ENABLED=false`,
`AUTO_ROUTER_ADMIN_TOKEN=synthetic-operator-only-ci`,
`AUTO_ROUTER_INTERNAL_SERVICE_TOKEN=synthetic-distinct-service-only-ci`,
with a 40 s timeout. `assert_mounted_admin_guards(app)` runs first as an
in-process effective-route invariant. Then `TestClient(app)` drives the **real
lifespan** (`with`) and applies these probes:

| Probe | Paths | Required status |
| --- | --- | --- |
| public health | `/health` | 200 |
| anonymous | `/admin/providers`, `/admin/context`, `/admin/ops/summary` | 401 or 403 |
| wrong token (`X-Admin-Token: synthetic-wrong`) | same three | 401 or 403 |
| operator positive (`X-Admin-Token: synthetic-operator-only-ci`) | same three | 200 |
| duplicate admin headers | `/admin/providers` | 401 or 403 |
| admin/internal-service token collision | `/admin/providers` | 401 or 403 |

Pass marker: `REAL_LIFESPAN_SYNTHETIC_OPERATOR_NEGATIVE_POSITIVE_PASS`. The
collision probe mutates `AUTO_ROUTER_INTERNAL_SERVICE_TOKEN` in-process to equal
the admin token and re-requests — this exercises `security.require_admin` via
`_admin_credential_is_separate`, plus the duplicated-header veto in
`require_admin`. The operator-positive result depends on the admin token being
distinct from all other configured service credentials.

## What passing does and does not establish

Establishes: real lifespan initializes under the isolated OCI; anonymous and
wrong credentials are rejected on all three admin GETs; a distinct synthetic
operator token is accepted; ambiguous duplicate headers and admin/service
credential collision are rejected. Does **not** establish: real production
operator credentials, real fleet admission or cutover, image registry
attestation, or a cross-replica shared-owner attempt broker. The executor fence
in `executor_auth.py` / `owner_binding.py` still returns 503
`shared_owner_attempt_authority_unverified` when strict owner binding is on:
the in-process `_ATTEMPTS` ledger is not rollback-resistant across hosts.

## Verification performed for this slice

Static and read-only only: inspected `git show 69068a9`; read the full
attested-review workflow and `secure_live.py`, `security.py`,
`owner_binding.py`, `executor_auth.py`; confirmed the target branch absent on
origin before push. Ran `git diff --check` and read-back on this note. No build,
no test execution, no Docker run, no hosted CI run, no network or image
registry access, no coordination writes. `py_compile` is not applicable (docs
only).

## NO_DATA

- No hosted-runner result for this gate was observed; pass/fail on `main` is
  unknown in this slice.
- No real image digest, Sigstore attestation or archive SHA-256 was fetched or
  verified here.
- No real operator credential, token, production database or host volume was
  read, written or exercised; all credentials above are synthetic literals.
- No fleet cutover, image load, service restart, DNS/firewall change or real
  admin endpoint exposure was performed or witnessed.
- No real shared-owner attempt-broker evidence; that fence remains HOLD.
