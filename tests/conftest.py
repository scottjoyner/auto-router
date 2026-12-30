from __future__ import annotations

import asyncio
import inspect
import os

import pytest

#: Individual tests whose assertions are about *this host's deployment* rather
#: than about the code.
#:
#: `discovered_lmstudio_providers` shells out to `tailscale status`, so provider
#: discovery reflects whichever LM Studio instances happen to be on the tailnet
#: right now. A handful of tests then assert against that inventory. Run on a host
#: with different models -- or none -- and they fail, though nothing is broken.
#:
#: Nine did exactly that. A suite whose red means "this host differs" teaches
#: people to ignore red, and a test that cannot tell *broken* from *not
#: provisioned here* is not reporting on the code.
#:
#: Listed per test, not per module. Gating whole modules was tried first and
#: over-skipped by 17: `test_config.py` and `test_health.py` hold real unit tests
#: that have nothing to do with live topology, and hiding them would trade a
#: visible lie for an invisible one.
#:
#: Opt in with AUTO_ROUTER_RUN_LIVE_TESTS=1 where the deployment is the thing
#: under test. Skipped rather than deleted, because on a correctly provisioned
#: host these are worth running.
LIVE_TREE_TESTS = frozenset({
    "test_end_to_end_fleet_smoke",
    "test_assistx_router_projection_surface",
    "test_backlog_burn_down_uses_real_dispatch_path",
    "test_macbook_air_provider_registry_includes_live_tailnet_models",
    "test_project_live_models_merges_registry_snapshots_into_context",
    "test_refresh_provider_models_survives_registry_write_failures",
    "test_refresh_provider_models_probes_all_enabled_providers_and_projects_context",
    "test_discovered_lmstudio_providers_include_context_services",
    "test_refresh_provider_models_replaces_stale_bootstrap_model_on_changed_node",
    # Probes /v1/models on the configured fleet. On a host whose fleet serves a
    # different inventory, declared models read as drift even though nothing
    # in the code changed. The recorded-snapshot test still gates registry
    # drift offline, so skipping this probe hides no real drift.
    "test_registry_matches_live_hosts",
})


def pytest_addoption(parser):
    parser.addoption(
        "--as-of",
        action="store",
        default=None,
        metavar="YYYY-MM-DD",
        help=(
            "date used to judge accepted-drift waiver review_by deadlines "
            "(default: today's date; AUTO_ROUTER_WAIVER_AS_OF is also honored)"
        ),
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "asyncio: run async test functions with asyncio")
    config.addinivalue_line(
        "markers", "live_tree: asserts something about this host's live fleet, not the code"
    )
    # The waiver test module judges deadlines through as_of(), which reads
    # AUTO_ROUTER_WAIVER_AS_OF. Registering --as-of here makes the audit clock
    # reachable from pytest/CI. With no flag the module uses the real current
    # date, so an overdue review_by fails instead of being silently excused by
    # the old frozen 2026-10-04 default.
    value = config.getoption("--as-of")
    if value:
        os.environ["AUTO_ROUTER_WAIVER_AS_OF"] = value


def pytest_collection_modifyitems(config, items):
    """Skip live-deployment assertions unless the operator opts in."""
    if os.environ.get("AUTO_ROUTER_RUN_LIVE_TESTS") == "1":
        return
    skip = pytest.mark.skip(
        reason="asserts this host's live fleet topology; set AUTO_ROUTER_RUN_LIVE_TESTS=1 to run"
    )
    for item in items:
        if item.name in LIVE_TREE_TESTS:
            item.add_marker("live_tree")
            item.add_marker(skip)


def pytest_pyfunc_call(pyfuncitem):
    if "asyncio" not in pyfuncitem.keywords:
        return None
    testfunction = pyfuncitem.obj
    if not inspect.iscoroutinefunction(testfunction):
        return None
    funcargs = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
    asyncio.run(testfunction(**funcargs))
    return True
