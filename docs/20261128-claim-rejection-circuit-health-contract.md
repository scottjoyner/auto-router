# Claim rejection vs. provider circuit health — contract note (2026-11-28)

Scope: record the isolation contract introduced by base commit `9fdc21b`
("Stop rejected claims without poisoning provider circuit health") and the
boundary of what was verified for this review slice. This note is documentation
only — no production behavior is changed.

## FACT (read from source at `9fdc21b`)

- There is one fail-closed choke point. `assert_executor_claim_current()`
  (`src/auto_router/claim_fence.py:26`) is invoked after admission wait and
  before any provider selection/network dispatch, in both paths:
  `main_live._admitted_dispatch` (`main_live.py:167`) and
  `main_live._admitted_dispatch_stream` (`main_live.py:200`). Admission leases
  are released in `finally` / `except BaseException` (`main_live.py:176,209`).
- Every rejection mode funnels into the single exception type
  `ExecutorClaimFenceError` (`claim_fence.py:11`): missing executor lineage
  (`:22`), absent/expired runtime projection (`:35`), stale generation (`:38`),
  incomplete identity (`:44`), unconfigured claim-status service (`:49`),
  HTTP client error (`:59`), non-200 status (`:60`), non-JSON body (`:67`),
  inactive/revoked claim (`:68`), claim identity mismatch (`:84`), and expired
  task lease (`:86`). A claim rejection is therefore distinguishable by type,
  not by message text.
- Authenticated internal AssistX service callers bypass the lookup entirely
  (`_executor_metadata`, `claim_fence.py:17-19`); the fence is a no-op for them.
- `main.py::_execute` catches `ExecutorClaimFenceError` in its own dedicated
  handler (`main.py:908`), separate from `ProviderError` (`:931`) and generic
  `Exception` (`:952`).
- On a claim rejection the handler: ends the in-flight marker (`:911`), frees
  reserved quota (`:913`), records usage with `error=exc` (`:914-926`), and
  raises `HTTPException(503, {"error": "executor_claim_verification_failed"})`
  (`:927-930`). It does **not** call `circuits.record_failure` or
  `circuits.record_success`, and it does **not** append to `stage_rejections` /
  `errors` — so the per-provider loop does not fall through to another
  candidate with the rejected request.
- By contrast, provider faults (`ProviderError`, `:935`) and unexpected errors
  (`:956`) do call `circuits.record_failure` and then append to the rejection
  lists (`:950,971`), allowing candidate retry. Claim rejection is thus
  explicitly excluded from provider-health accounting and retry.

## VERIFICATION performed for this slice

- Static read-back of the cited source and the base commit diff; no edits to
  production code. `git diff --check` clean; new file is Markdown, so
  `py_compile` is not applicable.
- Pre-existing hermetic coverage (not executed here, per brief):
  `tests/test_main_health.py::test_claim_fence_failure_does_not_trip_provider_or_retry`
  injects an `ExecutorClaimFenceError` through mocked `_dispatch` /
  `_dispatch_stream` with two candidates and asserts HTTP 503, exactly one
  dispatch attempt, no `record_failure`/`record_success`, one quota release,
  one inflight end, and one error usage record.
  `tests/test_claim_fence.py` injects claim-status responses via a fake
  `httpx.AsyncClient` (no network) to cover the fail-closed outcomes above.

## NO_DATA

- No tests were run; no builds, services, or network access beyond `git push`.
- No live AssistX claim-status service, provider, database, or Tailscale node
  was contacted. No real circuit-breaker counters or cooldowns were exercised
  under load, and no latency/throughput impact was measured.
- Claims about runtime behavior above are source-derived invariants, not
  observed runtime results.
