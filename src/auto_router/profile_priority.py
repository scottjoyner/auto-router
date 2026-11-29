"""Pure, deterministic policy-profile priority ordering.

``PolicyEngine.classify_profile`` applies an ordered chain of explicit routing
rules: the first rule that resolves to an *available* profile wins. This module
exposes that precedence chain as immutable, side-effect-free data so offline
tooling, dashboards, and tests can inspect and replay the ordering without
constructing a ``PolicyEngine`` or consulting provider health, learned latency,
or any other mutable state.

This is advisory only: it mirrors ``classify_profile``'s precedence for
documentation, diagnostics, and testing. It does not authorize or change
routes. Nothing here performs I/O, reads settings, or mutates its inputs.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass

from auto_router.models import Priority, RouterRequest
from auto_router.policy import privacy_forces_local

# Rule priorities are dense, strictly increasing integers. Lower values win.
# They are data, not behavior -- the order of ``profile_priority_rules`` is the
# authority; the numbers make the ordering easy to display and assert on.
_FIRST_PRIORITY = 10
_PRIORITY_STEP = 10

_HANDOFF_STAGES = frozenset({"handoff", "final", "finalized", "review_final"})


def _metadata(request: RouterRequest) -> dict:
    return request.metadata if isinstance(request.metadata, dict) else {}


def _requires_local(request: RouterRequest) -> bool:
    """Mirror ``PolicyEngine._request_requires_local_execution`` without an engine."""
    if (
        request.local_only
        or request.priority == Priority.local_only
        or request.allow_cloud is False
    ):
        return True
    return privacy_forces_local(_metadata(request), request.model)


def _model_startswith(request: RouterRequest, *prefixes: str) -> bool:
    return str(request.model or "").startswith(prefixes)


@dataclass(frozen=True)
class ProfilePriorityRule:
    """One immutable step in the profile-selection precedence chain."""

    name: str
    priority: int
    select: Callable[[RouterRequest, frozenset[str]], str | None]


# Definitions are kept as (name, selector) pairs; ``profile_priority_rules``
# assigns priorities from their order so the two can never drift apart.
_RULE_DEFINITIONS: tuple[tuple[str, Callable[[RouterRequest, frozenset[str]], str | None]], ...] = (
    (
        "sophia_local",
        lambda request, _available: (
            "sophia_realtime"
            if _model_startswith(request, "auto/sophia") and _requires_local(request)
            else None
        ),
    ),
    (
        "metadata_profile",
        lambda request, available: (
            str(_metadata(request).get("profile"))
            if isinstance(_metadata(request).get("profile"), str)
            and str(_metadata(request).get("profile")) in available
            else None
        ),
    ),
    (
        "workflow_handoff",
        lambda request, _available: (
            "iterative_review_handoff"
            if str(
                _metadata(request).get("workflow_stage")
                or _metadata(request).get("stage")
                or ""
            ).strip().lower() in _HANDOFF_STAGES
            else None
        ),
    ),
    (
        "privacy_local",
        lambda request, _available: "local_only" if _requires_local(request) else None,
    ),
    (
        "backlog_signals",
        lambda request, _available: (
            "backlog_burn"
            if (
                isinstance(_metadata(request).get("task_id"), str)
                or bool(_metadata(request).get("assistx_source"))
                or isinstance(request.task_id, str)
                or bool(request.agent_run_id)
            )
            else None
        ),
    ),
    (
        "priority_critical",
        lambda request, _available: (
            "high_priority_deliverable" if request.priority == Priority.critical else None
        ),
    ),
    (
        "priority_repo_critical",
        lambda request, _available: (
            "code_high_quality" if request.priority == Priority.repo_critical else None
        ),
    ),
    (
        "model_flash",
        lambda request, _available: (
            "flash_start_planner" if _model_startswith(request, "auto/flash") else None
        ),
    ),
    (
        "model_high",
        lambda request, _available: (
            "high_priority_deliverable" if _model_startswith(request, "auto/high") else None
        ),
    ),
    (
        "model_code",
        lambda request, _available: (
            "code_high_quality" if _model_startswith(request, "auto/code") else None
        ),
    ),
    (
        "model_review",
        lambda request, _available: (
            "iterative_review_handoff" if _model_startswith(request, "auto/review") else None
        ),
    ),
    (
        "model_sophia",
        lambda request, _available: (
            "sophia_realtime" if _model_startswith(request, "auto/sophia") else None
        ),
    ),
    (
        "model_backlog",
        lambda request, _available: (
            "backlog_burn" if _model_startswith(request, "auto/backlog") else None
        ),
    ),
    (
        "model_local_private",
        lambda request, _available: (
            "local_only"
            if _model_startswith(request, "auto/local", "auto/private")
            else None
        ),
    ),
    (
        "model_iterate",
        lambda request, _available: (
            "iterative_review_handoff" if _model_startswith(request, "auto/iterate") else None
        ),
    ),
)


def profile_priority_rules() -> tuple[ProfilePriorityRule, ...]:
    """Return the profile-selection rules, highest precedence first."""
    return tuple(
        ProfilePriorityRule(
            name=name,
            priority=_FIRST_PRIORITY + index * _PRIORITY_STEP,
            select=select,
        )
        for index, (name, select) in enumerate(_RULE_DEFINITIONS)
    )


def profile_priority_names() -> tuple[str, ...]:
    """Return rule names in their precedence order (highest first)."""
    return tuple(rule.name for rule in profile_priority_rules())


def ordered_profile_matches(
    request: RouterRequest,
    available_profiles: Collection[str],
) -> list[tuple[str, str]]:
    """Return every ``(rule_name, profile)`` match, highest precedence first.

    This is useful for explaining why a request resolved the way it did: a
    caller can see the lower-priority rules that were shadowed by the winner.
    Rules naming a profile that is not available are skipped.
    """
    available = frozenset(str(name) for name in available_profiles)
    matches: list[tuple[str, str]] = []
    for rule in profile_priority_rules():
        selected = rule.select(request, available)
        if selected is not None and selected in available:
            matches.append((rule.name, selected))
    return matches


def resolve_profile_priority(
    request: RouterRequest,
    available_profiles: Collection[str],
    default_profile: str,
) -> tuple[str, str]:
    """Return ``(rule_name, profile_name)`` for the highest-priority match.

    The first rule whose selected profile is present in ``available_profiles``
    wins; otherwise ``("default", default_profile)`` is returned. This mirrors
    ``PolicyEngine.classify_profile`` but never mutates ``request`` and never
    reads mutable router state.
    """
    matches = ordered_profile_matches(request, available_profiles)
    if matches:
        return matches[0]
    return "default", default_profile
