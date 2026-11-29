from __future__ import annotations

from auto_router.models import PolicyProfile, PolicyStage, Priority, RouterRequest, StagePurpose
from auto_router.profile_fit import classify_request_intent, rank_profiles, score_profile_fit


def _profile(
    *purposes: StagePurpose,
    capabilities: set[str] | None = None,
    optional: bool = False,
) -> PolicyProfile:
    caps = capabilities or set()
    return PolicyProfile(
        stages=[
            PolicyStage(
                purpose=purpose,
                required_capabilities=set(caps),
                optional=optional,
            )
            for purpose in purposes
        ]
    )


def _request(**kwargs: object) -> RouterRequest:
    return RouterRequest(request_id="req-1", route="chat_completions", **kwargs)


def test_embedding_route_ranks_embedding_profile_first() -> None:
    profiles = {
        "chat": _profile(StagePurpose.final, capabilities={"chat"}),
        "embed": _profile(StagePurpose.final, capabilities={"embed"}),
    }
    request = RouterRequest(
        request_id="req-1", route="embeddings", required_capabilities={"embed"}
    )

    assert classify_request_intent(request) == "embedding"
    assert [name for name, _ in rank_profiles(profiles, request)] == ["embed", "chat"]


def test_review_intent_prefers_refine_and_judge_stages() -> None:
    profiles = {
        "draft_only": _profile(StagePurpose.draft),
        "review": _profile(StagePurpose.refine, StagePurpose.judge),
    }
    request = _request(model="auto/review")

    assert classify_request_intent(request) == "review"
    assert rank_profiles(profiles, request)[0][0] == "review"


def test_flash_model_planning_intent_prefers_draft_stage() -> None:
    profiles = {
        "final": _profile(StagePurpose.final),
        "planner": _profile(StagePurpose.draft),
    }
    request = _request(model="auto/flash")

    assert classify_request_intent(request) == "planning"
    assert rank_profiles(profiles, request)[0][0] == "planner"


def test_critical_priority_rewards_multi_stage_profile() -> None:
    profiles = {
        "deep": _profile(StagePurpose.draft, StagePurpose.refine, StagePurpose.final),
        "single": _profile(StagePurpose.final),
    }

    assert rank_profiles(profiles, _request(priority=Priority.critical))[0][0] == "deep"


def test_background_priority_penalizes_multi_stage_profile() -> None:
    profiles = {
        "deep": _profile(StagePurpose.draft, StagePurpose.refine, StagePurpose.final),
        "single": _profile(StagePurpose.final),
    }

    assert rank_profiles(profiles, _request(priority=Priority.background))[0][0] == "single"


def test_missing_required_capabilities_lower_profile_fit() -> None:
    profiles = {
        "chat_only": _profile(StagePurpose.final, capabilities={"chat"}),
        "vision": _profile(StagePurpose.final, capabilities={"chat", "vision"}),
    }
    request = _request(required_capabilities={"chat", "vision"})

    assert rank_profiles(profiles, request)[0][0] == "vision"


def test_explicit_metadata_intent_overrides_model_alias() -> None:
    request = _request(model="auto/code", metadata={"intent": "summarize"})
    profiles = {
        "coding": _profile(StagePurpose.draft, StagePurpose.refine),
        "summary": _profile(StagePurpose.final),
    }

    assert classify_request_intent(request) == "summarize"
    assert rank_profiles(profiles, request)[0][0] == "summary"


def test_intent_aliases_normalize_to_canonical_intents() -> None:
    assert classify_request_intent(_request(metadata={"intent": "Realtime"})) == "realtime"
    assert classify_request_intent(_request(metadata={"request_kind": "code-review"})) == "review"
    assert classify_request_intent(_request(metadata={"intent": "summarization"})) == "summarize"
    assert classify_request_intent(_request()) == "chat"


def test_empty_profile_ranks_last() -> None:
    profiles = {"empty": PolicyProfile(stages=[]), "usable": _profile(StagePurpose.final)}
    request = _request()

    assert score_profile_fit(profiles["empty"], request) < 0
    assert [name for name, _ in rank_profiles(profiles, request)] == ["usable", "empty"]


def test_optional_stages_are_a_small_fit_penalty() -> None:
    lean = _profile(StagePurpose.final)
    padded = _profile(StagePurpose.final, StagePurpose.judge, optional=True)
    request = _request()

    assert score_profile_fit(lean, request) > score_profile_fit(padded, request)


def test_equal_scores_break_ties_by_profile_name() -> None:
    profiles = {"zeta": _profile(StagePurpose.final), "alpha": _profile(StagePurpose.final)}

    assert [name for name, _ in rank_profiles(profiles, _request())] == ["alpha", "zeta"]


def test_scoring_is_pure_and_repeatable() -> None:
    profile = _profile(
        StagePurpose.draft,
        StagePurpose.final,
        capabilities={"chat"},
        optional=True,
    )
    request = _request(
        model="auto/code",
        metadata={"intent": "review"},
        priority=Priority.repo_critical,
        required_capabilities={"chat"},
    )
    profile_before = profile.model_copy(deep=True)
    request_before = request.model_copy(deep=True)

    first = score_profile_fit(profile, request)
    assert first == score_profile_fit(profile, request)
    assert rank_profiles({"a": profile}, request)[0][1] == first
    assert profile == profile_before
    assert request == request_before
