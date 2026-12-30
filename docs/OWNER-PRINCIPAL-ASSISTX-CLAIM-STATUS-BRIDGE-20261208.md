# Auto-Router live AssistX owner-principal bridge

## What changed

Strict owner-bound inference no longer expects an unrelated upstream middleware to pre-populate `scope.state.verified_owner`. Before evaluating the owner binding, the executor-auth middleware now fetches the current task/claim record from AssistX using the router's private service credential and establishes the ASGI principal from that authoritative response.

The bridge accepts a principal only when all of the following match the signed executor token and current AssistX state:

- task ID
- claim ID
- agent ID
- approved projection generation
- unexpired task lease
- canonical owner issuer and subject

A pre-existing ASGI owner principal that conflicts with the live AssistX owner is rejected, never overwritten. Request JSON, request metadata, and arbitrary client headers are not sources of owner identity.

## Strict transport requirements

When `AUTO_ROUTER_REQUIRE_OWNER_BINDING=true`, the claim-status lookup requires:

- an HTTPS `AUTO_ROUTER_EXECUTOR_CLAIM_STATUS_URL`
- an absolute, existing `AUTO_ROUTER_EXECUTOR_CLAIM_CA_FILE` used as the trusted CA bundle
- `AUTO_ROUTER_ASSISTX_EXECUTOR_SERVICE_TOKEN`
- redirects disabled
- ambient proxy environment disabled (`trust_env=false`)
- a bounded 0.2–5.0 second timeout

Unavailable or untrusted AssistX authority returns HTTP 503. Revoked, expired, mismatched, or unowned claims fail closed before inference dispatch. The existing post-admission claim recheck remains in place and uses the same hardened lookup.

## Deliberately not activated

This is the owner-principal bridge only. It does not implement a shared monotonic attempt authority or provider-side effect fence. Strict owner inference therefore continues to return `503 shared_owner_attempt_authority_unverified` after successful principal binding. No local SQLite counter or environment override is accepted as a substitute.

AssistX main already contains a witness-before-commit attempt ledger and recoverable state-root capsules. The remaining integration work is an independently operated witness service, an authenticated reserve/consume broker API, and an effect-boundary check at the selected provider. Those are separate qualification gates.

## Qualification

Focused tests cover live owner establishment, owner mismatch, conflicting ASGI state, forged request metadata, AssistX unavailability, HTTPS/CA enforcement, redirect refusal, and the existing claim-fence behavior. The focused suite was run locally against the exact branch source: 56 passed, zero failed. The test runner used a temporary package-init shim because the isolated host Python lacks the router's full runtime dependency set; no production container or service configuration was changed.
