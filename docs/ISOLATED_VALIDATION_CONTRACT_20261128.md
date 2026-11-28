# Isolated-validation dependency contract (2026-11-28)

Scope: static review of `b21aca1` ("test(backlog): retain upstream admin
dependencies in isolated validation"). No production change, no build, no test
execution, no network beyond the review git push. FLEET_LAUNCH_HOLD remains
`SWAP_RESERVE_LOW,IO_PRESSURE,MEMORY_PRESSURE`.

## FACT (read from this tree)

- `src/auto_router/backlog_routes.py` imports `Depends` from `fastapi` and
  `require_admin` from `auto_router.security`, and registers three admin routes
  with `dependencies=[Depends(require_admin)]`: `POST /admin/backlog/dry-run`,
  `POST /admin/backlog/burn-down`, and `GET /admin/backlog/assistx/config`.
- `src/auto_router/security.py` defines `require_admin` using `fastapi.Header`,
  `fastapi.Request`, `fastapi.status`, `fastapi.security.HTTPBasic/HTTPBearer`
  and `auto_router.settings.get_settings`; with no `AUTO_ROUTER_ADMIN_TOKEN`
  configured it denies with 401 (deny-by-default).
- `tests/test_backlog_routes.py` imports `require_admin` and, only in
  `test_dry_run_reports_no_model_execution`, sets
  `app.dependency_overrides[require_admin] = lambda: None` with the comment
  "Exercise a successful authorized response; do not relax the deployed guard."
  The burn-down test does not override the guard.
- `pyproject.toml` keeps `fastapi`, `httpx`, and `pydantic` as core dependencies;
  `pytest`, `pytest-httpx`, and `neo4j` are extras. Filtering upstream admin
  dependencies out of an isolated validation environment removes imports that
  route registration and test collection actually require.

## Validation contract

1. An isolated validation environment must retain upstream admin dependencies:
   `fastapi` (including `fastapi.security`) and `auto_router.security` with its
   settings import. A dependency filter that drops them is invalid for these
   backlog endpoints, even if the rest of the suite collects.
2. Never relax the deployed guard to make an isolated run green. Authorization
   may be simulated only at the test boundary via `app.dependency_overrides`
   for `require_admin`, as the existing dry-run test does.
3. Keep the execution truth intact: `/admin/backlog/dry-run` is selection-only
   and `/admin/backlog/burn-down` is selection + outbox event dispatch. Their
   `execution` block reports zero verified model attempts and zero verified
   task completions; a delivered event is not a completion receipt. See
   `docs/BACKLOG_EXECUTION_EVIDENCE_20261102.md`.

## Verification performed (static only)

- `git diff --check`: clean.
- Read-back of the three source/test files above; imports and route decorators
  match the FACT lines.
- Byte-compile only (`python3 -m py_compile`, output directed to `/tmp`, no
  imports or test execution) of `src/auto_router/backlog_routes.py`,
  `tests/test_backlog_routes.py`, and `src/auto_router/security.py`: passed.

## NO_DATA

No isolated validation environment was built, no dependency filter was run, no
pip install or network fetch was made, and no pytest suite was executed. This
note records the contract for a future run; it does not claim that any filtered
requirement set collects, that the backlog tests pass in isolation, or that any
runtime admin request was observed. Such claims require a separately authorized
run with recorded output.
