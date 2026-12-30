# HOLD record — 2026-11-29

Verification source: `gh pr view <n> --json number,title,state,body,comments,url` on
`scottjoyner/auto-router`. No secret values were read or recorded. This is a read-only
record: no HOLD was bypassed, no PR was merged, deployed, or approved.

## #204 — fix(router): bound untrusted inference body before executor auth

- URL: https://github.com/scottjoyner/auto-router/pull/204
- State: **MERGED** 2026-11-28T19:59:10Z as `f7edca5c17d5faa037d0140afa143c647c56e0e6`.
- HOLD language in PR body/comments/reviews: **none observable via `gh pr view`**. The once-documented
  PR HOLD is discharged by the recorded merge; no active PR-level owner gate remains to lift.
- Separate production gate still documented in `docs/EXECUTOR-REQUEST-BODY-BOUND-20261018.md:51`:
  "GLM-5.3 production admission and automatic Lenovo fallback remain HOLD." Lifting that is an
  owner/production decision, not a PR merge action; not authorized here.

## #205 — Report expired signed runtime projection as degraded readiness

- URL: https://github.com/scottjoyner/auto-router/pull/205 — state **OPEN**.
- HOLD language (body): "Current pressure guard HOLD prevents new heavy builds." Also:
  "Exact combined remote CI, production deployment and successful inference remain outstanding.
  No credential changes, approval renewal, or service restart."
- Exact owner gates to lift:
  1. Exact-head **combined** remote CI green for the published blobs.
  2. Owner-authorized **production deployment** of the combined head.
  3. Recorded **successful inference** after that deployment.
  4. Owner lift of the **pressure guard HOLD** before any new heavy build.
  Until all four are satisfied: no heavy builds, no credential changes, no approval renewal,
  no service restart, no independent merge.

## #215 — Recovery response acceptance contract (review only)

- URL: https://github.com/scottjoyner/auto-router/pull/215 — state **OPEN**.
- HOLD language (body): "Require exact-head CI, trusted caller review and explicit release
  approval; do not merge or deploy."
- HOLD language (owner comment): "release HOLD. Keep draft and no deployment; current head
  diverges from #206, so do not merge independently without reconciliation." Offline image
  review in the same comment: "archive integrity PASS, provenance NOT_CHECKED,
  attestation_verified=false, release HOLD."
- Exact owner gates to lift:
  1. **Exact-head CI** green on remote head `848e27d558ddac4dc907e748652aa9ebab8e8f17`
     (tree `e8f899422f0f6de52b6b8c8459075e5144135e14`). Prior hosted runs and local
     873-passed unit evidence are explicitly not a substitute.
  2. **Trusted caller review** sign-off on that exact head.
  3. **Explicit owner release approval (GO)**, including attested provenance for the release
     image; current attestation is `false` and provenance is `NOT_CHECKED`.
  4. **Reconciliation with #206** before any merge (head diverges from #206).
  Until all four are satisfied: keep draft, no merge, no deployment.

## Newer held PRs (created after #215)

### #218 — Review only: integrate isolated recovery acceptance validator

- URL: https://github.com/scottjoyner/auto-router/pull/218 — state **OPEN**, created 2026-11-28T22:04:01Z.
- HOLD language (body): "These are not new-head results. Require exact-head hosted CI and review
  of base drift before integration. ... No deployment, merge, source release, or production
  changes authorized."
- Exact owner gates to lift:
  1. **Exact-head hosted CI** green on candidate `0395cbf3df22035532ce3ca113b831cc3e81727d`
     (pinned base `f7edca5c17d5faa037d0140afa143c647c56e0e6`); earlier candidate/workflow
     results do not substitute.
  2. **Owner review of base drift** before integration.
  3. **Explicit integration authorization** from the owner. Until then: no merge, deployment,
     source release, or production change.

### #219 — Strict offline recovery review adapter (stacked review only)

- URL: https://github.com/scottjoyner/auto-router/pull/219 — state **OPEN**, created 2026-11-28T22:05:14Z.
- HOLD language (body): "Requires explicit trusted context, `resource_hold` is True, category-specific
  IDs, no non-null tool fields, UTF-8 byte bound. ... No live caller, authentication integration,
  custody promotion or deployment. Require hosted checks and owner review." Stacked on draft #215.
- Exact owner gates to lift:
  1. **Hosted checks** green on the exact tree `699b43d512e5edc909e7ef8181c1807136acfb15`.
  2. **Owner review** sign-off, and resolution of the #215 stack it is based on.
  3. Preserve `resource_hold = True` and the stated strict input constraints; no live caller,
     auth integration, custody promotion, or deployment until explicitly authorized.

## Related, not HOLD-bearing

- #206 (https://github.com/scottjoyner/auto-router/pull/206) is OPEN with a "Release boundary:
  Draft pending exact-head CI, review, and approved deployment"; no explicit HOLD language in
  `gh pr view`. It is named as the reconciliation dependency for #215.

## Verification summary

Confirmed via `gh pr view` only: #204 merged (no PR-level HOLD text); #205, #215, #218, #219
open with the quoted HOLD language and the owner gates above. No gate was claimed satisfied,
no approval/deployment performed, and no secret value included.
