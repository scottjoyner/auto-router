"""Pure, deterministic advisory scoring of policy-profile fit.

``PolicyEngine.classify_profile`` intentionally uses explicit routing rules.
This module answers a narrower, different question: how well does a *candidate
profile's stage structure* fit a request? It is meant for offline tooling,
dashboards, and tests that need a stable ranking without consulting provider
health, learned latency, or any other mutable/external state.

The helpers here perform no I/O, read no settings, and never mutate their
inputs. Scores are advisory: they rank profiles, they do not authorize routes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, cast

from auto_router.models import PolicyProfile, Priority, RouterRequest, StagePurpose

RequestIntent = Literal[
    "embedding",
    "realtime",
    "planning",
    "review",
    "summarize",
    "compress",
    "extract",
    "code",
    "batch_work",
    "chat",
]

_INTENTS: frozenset[str] = frozenset(
    {
        "embedding",
        "realtime",
        "planning",
        "review",
        "summarize",
        "compress",
        "extract",
        "code",
        "batch_work",
        "chat",
    }
)

_INTENT_ALIASES: dict[str, str] = {
    "code_review": "review",
    "iteration": "review",
    "summarization": "summarize",
    "batch": "batch_work",
    "tool_use": "code",
}

_MODEL_INTENTS: tuple[tuple[str, RequestIntent], ...] = (
    ("auto/flash", "planning"),
    ("auto/sophia", "realtime"),
    ("auto/review", "review"),
    ("auto/iterate", "review"),
    ("auto/summarize", "summarize"),
    ("auto/summary", "summarize"),
    ("auto/compress", "compress"),
    ("auto/extract", "extract"),
    ("auto/code", "code"),
    ("auto/backlog", "batch_work"),
)

_PURPOSE_BY_INTENT: dict[RequestIntent, frozenset[StagePurpose]] = {
    "embedding": frozenset({StagePurpose.final}),
    "realtime": frozenset({StagePurpose.final}),
    "planning": frozenset({StagePurpose.draft}),
    "review": frozenset({StagePurpose.refine, StagePurpose.judge}),
    "summarize": frozenset({StagePurpose.final}),
    "compress": frozenset({StagePurpose.final}),
    "extract": frozenset({StagePurpose.final}),
    "code": frozenset(
        {StagePurpose.draft, StagePurpose.refine, StagePurpose.judge, StagePurpose.final}
    ),
    "batch_work": frozenset({StagePurpose.draft, StagePurpose.final}),
    "chat": frozenset({StagePurpose.final}),
}

_DEEP_PRIORITIES = frozenset({Priority.critical, Priority.repo_critical})
_SHALLOW_PRIORITIES = frozenset({Priority.batch, Priority.background})

_CAPABILITY_BONUS = 10.0
_MISSING_CAPABILITY_PENALTY = 5.0
_PURPOSE_BONUS = 8.0
_STAGE_DEPTH_WEIGHT = 3.0
_OPTIONAL_STAGE_PENALTY = 1.0
# A profile with no stages cannot serve a request; rank it below every usable one.
_EMPTY_PROFILE_SCORE = -100.0


def classify_request_intent(request: RouterRequest) -> RequestIntent:
    """Classify a request into a coarse *routing intent*.

    The route type wins first, then an explicit metadata intent, then the
    ``auto/`` model prefix. Everything else is plain chat. This is independent
    of privacy/quota classification and of the benchmark task-family helper.
    """
    if request.route == "embeddings":
        return "embedding"
    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    raw = str(metadata.get("intent") or metadata.get("request_kind") or "")
    raw = raw.strip().lower().replace("-", "_").replace(" ", "_")
    raw = _INTENT_ALIASES.get(raw, raw)
    if raw in _INTENTS:
        return cast(RequestIntent, raw)
    model = str(request.model or "").strip().lower()
    for prefix, intent in _MODEL_INTENTS:
        if model.startswith(prefix):
            return intent
    return "chat"


def score_profile_fit(
    profile: PolicyProfile,
    request: RouterRequest,
    intent: RequestIntent | None = None,
) -> float:
    """Score how well a profile's stages fit the request (higher is better).

    The score blends three deterministic signals: coverage of the capabilities
    the request actually needs, whether the profile offers a stage whose purpose
    suits the request's intent, and whether its stage depth suits the request's
    priority (deep for critical work, shallow for batch/background work).
    """
    stages = profile.stages
    if not stages:
        return _EMPTY_PROFILE_SCORE
    resolved_intent = intent or classify_request_intent(request)

    profile_capabilities: set[str] = set()
    for stage in stages:
        profile_capabilities.update(stage.required_capabilities)
    missing = set(request.required_capabilities) - profile_capabilities
    score = _CAPABILITY_BONUS - _MISSING_CAPABILITY_PENALTY * len(missing)

    preferred = _PURPOSE_BY_INTENT.get(resolved_intent, frozenset({StagePurpose.final}))
    score += _PURPOSE_BONUS if any(s.purpose in preferred for s in stages) else -_PURPOSE_BONUS

    depth = len(stages) - 1
    if request.priority in _DEEP_PRIORITIES:
        score += _STAGE_DEPTH_WEIGHT * depth
    elif request.priority in _SHALLOW_PRIORITIES:
        score -= _STAGE_DEPTH_WEIGHT * depth

    score -= _OPTIONAL_STAGE_PENALTY * sum(1 for stage in stages if stage.optional)
    return score


def rank_profiles(
    profiles: Mapping[str, PolicyProfile],
    request: RouterRequest,
) -> list[tuple[str, float]]:
    """Return ``(profile_name, fit_score)`` pairs ordered best-first.

    Ties are broken by profile name so identical profiles always produce the
    same ordering, independent of dict insertion order.
    """
    intent = classify_request_intent(request)
    ranked = [
        (name, score_profile_fit(profile, request, intent))
        for name, profile in profiles.items()
    ]
    ranked.sort(key=lambda item: (-item[1], item[0]))
    return ranked
