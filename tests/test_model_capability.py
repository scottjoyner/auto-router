"""Hermetic tests for pure model capability matching.

No network, settings, providers, databases or filesystem access is involved:
only plain dictionaries and in-memory pydantic models.
"""

from __future__ import annotations

from copy import deepcopy

from auto_router.model_capability import (
    CapabilityMatch,
    best_capability_match,
    capability_coverage,
    declared_capabilities,
    evaluate_capability_match,
    filter_capable_models,
    infer_capabilities,
    missing_capabilities,
    model_capabilities,
    model_id_of,
    normalize_capabilities,
    rank_capability_matches,
)
from auto_router.models import ModelConfig


def _model(alias: str, caps: list[str], **extra: object) -> ModelConfig:
    return ModelConfig(alias=alias, provider_model=alias, capabilities=set(caps), **extra)


def test_normalize_capabilities_canonicalizes_aliases_and_dedupes() -> None:
    assert normalize_capabilities(" Chat, TOOL_CALL , long-context, chat ") == {
        "chat",
        "tool_use",
        "large_context",
    }
    normalized = normalize_capabilities(["Image_Input", "stream", "json"])
    assert normalized == {"vision", "streaming", "json"}
    assert normalize_capabilities(None) == frozenset()
    assert normalize_capabilities(42) == frozenset()
    assert normalize_capabilities("") == frozenset()


def test_normalize_capabilities_accepts_mappings() -> None:
    assert normalize_capabilities({"chat": True, "code": True, "vision": False}) == {"chat", "code"}
    assert normalize_capabilities({"capabilities": ["REASONING", "json"]}) == {"reasoning", "json"}
    assert normalize_capabilities({"caps": "embed"}) == {"embed"}


def test_declared_capabilities_and_model_id_of_read_models_and_dicts() -> None:
    model = _model("a", ["chat", "tool_call"])
    assert declared_capabilities(model) == {"chat", "tool_use"}
    assert declared_capabilities({"capabilities": ["vision"]}) == {"vision"}
    assert declared_capabilities({}) == frozenset()
    assert model_id_of(model) == "a"
    assert model_id_of({"alias": " b ", "provider_model": "c"}) == "b"
    assert model_id_of("  d  ") == "d"
    assert model_id_of({}) == ""


def test_infer_capabilities_matches_live_model_guessing() -> None:
    assert infer_capabilities("text-embedding-3") == {"embed"}
    assert infer_capabilities("x", {"type": "embedding"}) == {"embed"}
    assert infer_capabilities("qwen-vl") == {"vision", "chat", "completion"}
    arch_caps = infer_capabilities("x", {"architecture": "VisionTransformer"})
    assert arch_caps == {"vision", "chat", "completion"}
    assert infer_capabilities("local-9b") == {"chat", "completion"}
    assert infer_capabilities("") == frozenset()


def test_model_capabilities_prefers_declared_and_infers_only_as_fallback() -> None:
    assert model_capabilities(_model("qwen-vl", ["chat"])) == {"chat"}
    assert model_capabilities({"alias": "qwen-vl"}) == {"vision", "chat", "completion"}
    assert model_capabilities({"alias": "qwen-vl"}, infer=False) == frozenset()
    assert model_capabilities({"alias": "x", "metadata": {"type": "embedding"}}) == {"embed"}


def test_missing_capabilities_and_coverage_handle_empty_requirements() -> None:
    assert missing_capabilities("chat, code", "chat") == {"code"}
    assert missing_capabilities("chat", "chat, code") == frozenset()
    assert capability_coverage("chat, code", "chat") == 0.5
    assert capability_coverage("chat", "chat") == 1.0
    assert capability_coverage("", "anything") == 1.0


def test_evaluate_capability_match_explains_satisfied_and_partial_models() -> None:
    full = evaluate_capability_match(_model("full", ["chat", "code", "json"]), "chat, code")
    assert full == CapabilityMatch(
        model_id="full",
        matched=frozenset({"chat", "code"}),
        missing=frozenset(),
        coverage=1.0,
    )
    assert full.satisfied

    partial = evaluate_capability_match(
        {"alias": "partial", "capabilities": ["chat"]}, "chat, vision"
    )
    assert partial.matched == {"chat"}
    assert partial.missing == {"vision"}
    assert partial.coverage == 0.5
    assert not partial.satisfied

    inferred = evaluate_capability_match({"alias": "tiny-vl"}, "vision")
    assert inferred.satisfied


def test_rank_capability_matches_is_deterministic_and_order_independent() -> None:
    models = [
        _model("z-partial", ["chat"]),
        _model("b-full", ["chat", "code"]),
        _model("a-full", ["chat", "code"]),
    ]
    expected = ["a-full", "b-full", "z-partial"]
    assert [match.model_id for match in rank_capability_matches(models, "chat, code")] == expected
    reversed_matches = rank_capability_matches(list(reversed(models)), "chat, code")
    assert [match.model_id for match in reversed_matches] == expected


def test_best_capability_match_enforces_require_all() -> None:
    models = [_model("partial", ["chat"]), _model("full", ["chat", "code"])]
    full = best_capability_match(models, "chat, code")
    assert full is not None and full.model_id == "full"

    best = best_capability_match(models, "chat, code, vision", require_all=False)
    assert best is not None and best.model_id == "full"
    assert round(best.coverage, 3) == 0.667

    assert best_capability_match(models, "chat, code, vision") is None
    assert best_capability_match([], "chat") is None


def test_filter_capable_models_preserves_input_order() -> None:
    models = [_model("one", ["chat"]), _model("two", ["embed"]), _model("three", ["chat", "code"])]
    capable = filter_capable_models(models, "chat")
    assert [model_id_of(model) for model in capable] == ["one", "three"]


def test_helpers_do_not_mutate_inputs() -> None:
    model = _model("a", ["CHAT", "tool_call"])
    snapshot = deepcopy(model)
    record = {"alias": "b", "capabilities": ["vision"]}
    record_snapshot = deepcopy(record)

    evaluate_capability_match(model, "chat, tool_use")
    rank_capability_matches([model, record], "chat")
    filter_capable_models([model, record], "chat")
    best_capability_match([model, record], "chat")

    assert model == snapshot
    assert record == record_snapshot
