# Owner / distributed-hold contract — static survey snapshot

November 29, 2026. REVIEW-ONLY. Static checks only. No builds, test execution,
services, network, deployment, gate change or production change.

This note consolidates the CURRENT (source-anchored) hold contract for owner-bound
inference and the distributed attempt/spend authority that gates it. It records
FACT vs NO_DATA; it does not claim any authority is live or verified.

## FACT — where the fence lives (read from source)

`src/auto_router/owner_binding.py`:

- `owner_binding_required()` reads `AUTO_ROUTER_REQUIRE_OWNER_BINDING`, default
  `"false"`. Empty/0/false/off/no disable it; any unknown value (including a
  typo such as `tru`) FAILS CLOSED to enabled (lines 20-25).
- `_identity()` accepts only a canonical `owner_issuer` + `owner_subject` pair,
  each a `str` of length 1..160 with no surrounding or embedded whitespace
  (lines 28-41).
- `bound_principal(scope, claims)` requires a separately authenticated
  `scope.state.verified_owner` with `authenticated is True`, then requires the
  signed token owner to equal it exactly. Owner fields in request JSON or a
  client HTTP header are never read (lines 44-56).
- `assert_claim_owner(owner, active)` compares the independently fetched AssistX
  claim-status owner to the executor-token owner (lines 59-66).

`src/auto_router/claim_fence.py` — `assert_executor_claim_current()` (lines 17-93):
rejects caller-supplied `assistx_service` identity; requires a fresh runtime
projection with matching generation; requires task/claim/agent identity; requires
an HTTP claim-status response with `active is True` and exactly matching
task/claim/agent/generation; calls `assert_claim_owner`; and requires
`lease_expires_at_ts > now_ms`. This is the NETWORK path — not exercised here.

`src/auto_router/executor_auth.py` (lines 289-304): in strict owner mode
(`owner_binding_required()` True) the middleware returns HTTP 503 with detail
`shared_owner_attempt_authority_unverified` BEFORE `_ATTEMPTS.acquire()` runs.
The reason is stated in-source: only an in-process `_ATTEMPTS` ledger exists; a
restarted process or another host could replay the same signed JTI. A local
SQLite path (`AUTO_ROUTER_OWNER_ATTEMPT_DB_PATH`), a caller env flag
(`AUTO_ROUTER_SHARED_LEDGER_VERIFIED`), or a verified owner alone does NOT
establish cross-host, rollback-resistant fencing. Existing tests
(`tests/test_executor_auth.py::test_strict_owner_no_local_or_environment_override_of_shared_spend`,
`tests/test_owner_binding.py`) pin these behaviors; no new test was added here
because those cases are already covered.

## FACT — the hold contract

1. Strict owner binding defaults OFF. Enabling it now intentionally DENIES
   otherwise-authorized requests: owner must be independently issued and stored
   by AssistX and injected internally by a verified gateway.
2. Even with a valid signed owner token, matching verified gateway principal,
   fresh projection and matching claim-status lease, strict owner inference is
   HELD at 503 until a single externally governed, monotonic attempt/spend
   authority shared by EVERY router replica is integrated and verified.
3. No process-local attempt is consumed while the hold is active. This is a
   deny-only consumer fence, not two-human-user acceptance and not an owner
   identity producer.

## Verification performed (this date, static only)

- Bounded survey: top-level tree, `README.md`, `owner_binding.py`,
  `claim_fence.py`, `executor_auth.py` and their tests; no broad scans.
- `git diff --check` on this change: clean (no whitespace errors).
- Read-back of this file: confirmed.
- `py_compile`: not applicable — this change adds Markdown only; no `.py` source
  was edited. No test suite was executed.
- No gate, config, service, coordinate-state or production file was changed.

## NO_DATA

- No real AssistX claim-status service, JWT, gateway principal, lease, attempt
  ledger or distributed broker was contacted, injected or verified.
- No evidence was gathered that a cross-host, rollback-resistant shared attempt
  authority exists; whether the hold can be lifted is UNKNOWN (NO_DATA).
- No runtime, latency, capacity, storage or deployment claim is made here.

## What would lift the hold (not done, not authorized here)

Integrate and independently verify a shared monotonic owner-scoped attempt/spend
authority across every replica, then prove owner immutability/revocation from
authoritative AssistX state, a verified gateway principal, and negative tests for
swapped owner, stale projection, revoked claim, cross-user replay and restart —
only then re-qualify any production path. See
`docs/OWNER-BOUND-INFERENCE-DENY-GATE-20261018.md`.
