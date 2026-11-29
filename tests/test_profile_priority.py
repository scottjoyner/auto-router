from __future__ import annotations

import pytest

from auto_router.config import PolicyRegistry, ProviderRegistry
from auto_router.models import PolicyProfile, Priority, RouterRequest
from auto_router.policy import PolicyEngine
from auto_router.profile_priority import (
    ordered_profile_matches,
    profile_priority_names,
    profile_priority_rules,
    resolve_profile_priority,
)

ALL_PROFILES = (
    "interactive_balanced",
    "local_planner",
    "high_priority_deliverable",
    "code_high_quality",
    "iterative_review_handoff",
    "sophia_realtime",
    "backlog_burn",
    "flash_start_planner",
    "summarization_local",
    "compression_local",
    "extraction_local",
    "local_only",
)
DEFAULT = "interactive_balanced"


def _request(**kwargs: object) -> RouterRequest:
    return RouterRequest(request_id="req-1", route="chat_completions", **kwargs)


def _resolve(request: RouterRequest, available: tuple[str, ...] = ALL_PROFILES) -> tuple[str, str]:
    return resolve_profile_priority(request, available, DEFAULT)


def test_rule_order_is_stable_and_priorities_strictly_increase() -> None:
    assert profile_priority_names() == (
        "sophia_local",
        "metadata_profile",
        "workflow_handoff",
        "privacy_local",
        "backlog_signals",
        "priority_critical",
        "priority_repo_critical",
        "model_flash",
        "model_high",
        "model_code",
        "model_review",
        "model_sophia",
        "model_backlog",
        "model_local_private",
        "model_iterate",
    )
    rules = profile_priority_rules()
    assert [rule.name for rule in rules] == list(profile_priority_names())
    priorities = [rule.priority for rule in rules]
    assert priorities == sorted(priorities)
    assert len(set(priorities)) == len(priorities)
    assert profile_priority_rules() == rules
    assert [rule.name for rule in rules] == [
        rule.name for rule in profile_priority_rules()
    ]


def test_sophia_local_outweighs_metadata_profile() -> None:
    request = _request(
        model="auto/sophia:latest",
        metadata={"profile": "code_high_quality", "privacy": "private"},
        priority=Priority.critical,
    )
    assert _resolve(request) == ("sophia_local", "sophia_realtime")


def test_metadata_profile_outweighs_workflow_and_priority() -> None:
    request = _request(
        metadata={"profile": "code_high_quality", "workflow_stage": "final"},
        priority=Priority.critical,
    )
    assert _resolve(request) == ("metadata_profile", "code_high_quality")


def test_unknown_metadata_profile_falls_through_to_next_rule() -> None:
    request = _request(
        metadata={"profile": "not_installed", "workflow_stage": "handoff"}
    )
    assert _resolve(request) == ("workflow_handoff", "iterative_review_handoff")


def test_workflow_handoff_outweighs_privacy_local() -> None:
    request = _request(metadata={"stage": "review_final", "privacy": "private"})
    assert _resolve(request) == ("workflow_handoff", "iterative_review_handoff")


def test_privacy_local_outweighs_backlog_and_priority() -> None:
    request = _request(
        metadata={"privacy": "private"},
        task_id="task-1",
        priority=Priority.critical,
    )
    assert _resolve(request) == ("privacy_local", "local_only")


def test_backlog_signals_outweigh_priority_rules() -> None:
    request = _request(metadata={"assistx_source": True}, priority=Priority.critical)
    assert _resolve(request) == ("backlog_signals", "backlog_burn")
    assert _resolve(_request(agent_run_id="run-1")) == ("backlog_signals", "backlog_burn")
    assert _resolve(_request(task_id="task-2")) == ("backlog_signals", "backlog_burn")


def test_priority_rules_outweigh_model_prefixes() -> None:
    request = _request(model="auto/flash", priority=Priority.repo_critical)
    assert _resolve(request) == ("priority_repo_critical", "code_high_quality")
    request = _request(model="auto/code", priority=Priority.critical)
    assert _resolve(request) == ("priority_critical", "high_priority_deliverable")


@pytest.mark.parametrize(
    ("model", "rule", "profile"),
    [
        ("auto/flash:14b", "model_flash", "flash_start_planner"),
        ("auto/high:70b", "model_high", "high_priority_deliverable"),
        ("auto/code:32b", "model_code", "code_high_quality"),
        ("auto/review:32b", "model_review", "iterative_review_handoff"),
        ("auto/backlog:8b", "model_backlog", "backlog_burn"),
        # auto/local and auto/private also satisfy privacy_forces_local, so the
        # earlier privacy_local rule wins (same profile, precedence documented).
        ("auto/local:8b", "privacy_local", "local_only"),
        ("auto/private:8b", "privacy_local", "local_only"),
        ("auto/iterate:8b", "model_iterate", "iterative_review_handoff"),
    ],
)
def test_model_prefix_precedence(model: str, rule: str, profile: str) -> None:
    assert _resolve(_request(model=model)) == (rule, profile)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"local_only": True},
        {"priority": Priority.local_only},
        {"allow_cloud": False},
        {"metadata": {"sensitive": True}},
        {"metadata": {"markers": ["credentials"]}},
    ],
)
def test_local_execution_flags_force_local_profile(kwargs: dict) -> None:
    assert _resolve(_request(**kwargs)) == ("privacy_local", "local_only")


def test_unavailable_profile_is_skipped_in_favor_of_next_rule() -> None:
    available = tuple(name for name in ALL_PROFILES if name != "sophia_realtime")
    request = _request(model="auto/sophia:latest")
    # The higher-precedence sophia_local match names an unavailable profile, so
    # it (and the later model_sophia rule) are skipped; the next available rule
    # wins instead of falling through to the default.
    remaining = [name for name, _ in ordered_profile_matches(request, available)]
    assert "sophia_local" not in remaining
    assert "model_sophia" not in remaining
    assert _resolve(request, available) == ("privacy_local", "local_only")


def test_default_when_nothing_matches() -> None:
    assert _resolve(_request()) == ("default", DEFAULT)


def test_ordered_matches_reports_shadowed_rules_in_precedence_order() -> None:
    request = _request(
        model="auto/sophia:latest",
        task_id="task-3",
        priority=Priority.critical,
        metadata={"profile": "code_high_quality"},
    )
    matches = ordered_profile_matches(request, ALL_PROFILES)
    assert [name for name, _ in matches] == [
        "sophia_local",
        "metadata_profile",
        "privacy_local",
        "backlog_signals",
        "priority_critical",
        "model_sophia",
    ]
    assert matches[0] == _resolve(request)


def test_resolution_is_pure_and_repeatable() -> None:
    metadata = {"profile": "code_high_quality", "markers": ["private"]}
    request = _request(model="auto/code:32b", metadata=metadata)
    available = list(ALL_PROFILES)
    before = request.model_dump()
    first = resolve_profile_priority(request, available, DEFAULT)
    second = resolve_profile_priority(request, available, DEFAULT)
    assert first == second
    assert request.model_dump() == before
    assert available == list(ALL_PROFILES)


def test_matches_classify_profile_across_request_matrix() -> None:
    engine = PolicyEngine(
        providers=ProviderRegistry(),
        policies=PolicyRegistry(profiles={name: PolicyProfile() for name in ALL_PROFILES}),
        default_profile=DEFAULT,
    )
    requests = [
        _request(),
        _request(model="auto/sophia:latest"),
        _request(model="auto/sophia:latest", metadata={"profile": "code_high_quality"}),
        _request(metadata={"profile": "flash_start_planner"}),
        _request(metadata={"profile": "uninstalled"}),
        _request(metadata={"workflow_stage": "final"}),
        _request(metadata={"stage": "finalized", "privacy": "private"}),
        _request(metadata={"privacy": "internal"}),
        _request(metadata={"markers": ["credentials"]}),
        _request(local_only=True),
        _request(allow_cloud=False),
        _request(priority=Priority.local_only),
        _request(task_id="task-9"),
        _request(agent_run_id="run-9"),
        _request(priority=Priority.critical),
        _request(priority=Priority.repo_critical),
        _request(model="auto/flash:14b"),
        _request(model="auto/high:70b"),
        _request(model="auto/code:32b"),
        _request(model="auto/review:32b"),
        _request(model="auto/backlog:8b"),
        _request(model="auto/local:8b"),
        _request(model="auto/private:8b"),
        _request(model="auto/iterate:8b"),
        _request(model="auto/code:32b", priority=Priority.critical),
        _request(model="auto/flash:14b", task_id="task-10"),
    ]
    for request in requests:
        assert _resolve(request)[1] == engine.classify_profile(request), request
