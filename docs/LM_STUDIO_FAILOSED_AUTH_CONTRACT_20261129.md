# LM Studio fail-closed auth contract — 2026-11-29

Static, read-only record of the provider/admin credential contract at base
commit `a59a8f5` ("security(router): fail closed on LM Studio auth failures
and allow private token files"). It documents what the code does; it does not
change production behavior, admit any provider, or authorize a cutover.

This note also supersedes the narrower wording in `docs/SECURITY_PRIVACY.md`
("Treat provider API keys as environment-managed secrets only"): as of
`a59a8f5` an owner-only token file is an explicit alternative source, with the
env/file/header conflict cases failing closed.

## FACT — source anchors

- `src/auto_router/provider_credential_file.py::read_provider_token_file`
  accepts only an absolute path (`provider_token_absolute_file_required`),
  opens with `O_NOFOLLOW | O_NONBLOCK`, and requires a regular file owned by
  the process uid (`provider_token_owner_or_type_invalid`). Any group/world
  mode bit, or missing owner-read bit, is rejected
  (`provider_token_mode_invalid`). File size must be 12..2050 bytes
  (`provider_token_length_invalid`), the read must match `fstat` size
  (`provider_token_read_race`), bytes must be ASCII with an optional single
  trailing newline (`provider_token_encoding_invalid`), and the stripped token
  must match `^[!-~]{12,2048}$` (`provider_token_invalid_format`). Any `OSError`
  becomes `provider_token_unavailable`. Token bytes stay in process memory.
- `src/auto_router/providers.py::OpenAICompatibleProvider.is_configured`
  returns False when both `api_key_file` and `api_key_env` are set, or when the
  token file is unavailable/unsafe. `_headers()` raises
  `ProviderError("conflicting provider token sources", retryable=False)` when
  `api_key_file` is combined with `api_key_env` or a caller-supplied
  `Authorization` header; a held token becomes
  `provider credentials unavailable: ...` (also non-retryable). Tokenless
  LM Studio callers keep legacy behavior only until their explicit migration.
- `src/auto_router/providers.py::health` treats 401/403 as denied credentials,
  not a healthy loaded model; redirects and all other non-2xx statuses also
  fail readiness. No credential is sent when the provider is unconfigured, so
  a missing secret does not open a provider request.
- `src/auto_router/security.py::require_admin` returns 401 when
  `AUTO_ROUTER_ADMIN_TOKEN` is empty; `require_route_decision_token` returns
  401 when the expected token or the `Bearer` value is missing. Both use
  `secrets.compare_digest`. `src/auto_router/owner_binding.py` fails closed on
  unknown/typo values of `AUTO_ROUTER_REQUIRE_OWNER_BINDING`, not just on the
  explicit opt-in spellings.

## Verification performed (static only)

- Read the base commit diff and the four source modules above; confirmed the
  contract statements against the code, not against prose.
- `git diff --check` on this note: clean.
- `python3 -m py_compile` is not applicable (documentation-only change).
- No builds, no test execution, no services started, no inference, no token
  generation, no network I/O except the git push of this branch.

Existing hermetic coverage for these predicates is in
`tests/test_xwing_lmstudio_private_token_admission.py`,
`tests/test_owner_binding.py`, `tests/test_ops_admin_auth.py`, and
`tests/test_route_decision_auth.py`; none were executed or modified here.

## NO_DATA — explicitly not verified

- No live LM Studio endpoint was contacted; no 401/403/redirect behavior was
  observed at runtime.
- No real token, token file, admin token, or route-decision token was read,
  created, or transmitted. All verification is source inspection.
- No claim fence, owner binding, slot admission, model residency, or loadout
  authority was exercised; this note does not make a provider routable.
- No statement is made about host/firewall reachability or Tailnet grants.
