"""Hermetic tests for pure request classification signal normalization."""

from __future__ import annotations

from types import SimpleNamespace

from auto_router.models import Priority, RouterRequest
from auto_router.request_classifier import (
    RequestClassification,
    classification_fingerprint,
    model_family,
    normalize_capability_tokens,
    normalize_family,
    normalize_kind,
    normalize_priority,
    normalize_request_signals,
    normalize_route,
    normalize_token,
)


def test_normalize_token_is_case_separator_and_alias_aware() -> None:
    assert normalize_token("  Code-Review ", {"code_review": "review"}) == "review"
    assert normalize_token("X__Trace ID", {"x_trace_id": "trace"}) == "trace"
    assert normalize_token("--My--Token--") == "my_token"
    assert normalize_token(None) == ""
    assert normalize_token(42) == "42"


def test_each_signal_normalizer_applies_its_own_alias_map() -> None:
    assert normalize_family("Code") == "coding"
    assert normalize_family("SEARCH") == "reasoning"
    assert normalize_family("unknown-kind") == "unknown_kind"
    assert normalize_kind("refactor") == "code"
    assert normalize_kind("summarization") == "refinement"
    assert normalize_kind("mystery") == "mystery"
    assert normalize_route("Chat") == "chat_completions"
    assert normalize_route("responses") == "responses"
    assert normalize_route("") == ""
    assert normalize_priority("REPO CRITICAL") == "repo_critical"
    assert normalize_priority("urgent") == "high"
    assert normalize_priority("medium") == "normal"


def test_model_family_extracts_the_canonical_prefix() -> None:
    assert model_family("Auto/Code-v2") == "auto"
    assert model_family("auto/review") == "auto"
    assert model_family("llama-3.1-8b") == "llama_3_1_8b"
    assert model_family(None) == ""


def test_capability_tokens_are_deduplicated_and_order_independent() -> None:
    first = normalize_capability_tokens(["tool-use", "stream", "tool_use"])
    second = normalize_capability_tokens({"stream", "tool use"})
    assert first == second == {"tool_use", "stream"}

    assert normalize_capability_tokens("vision, json") == {"vision", "json"}
    assert normalize_capability_tokens({"vision": True, "json": False}) == {"vision"}
    assert normalize_capability_tokens({"capabilities": ["json"]}) == {"json"}
    assert normalize_capability_tokens(None) == frozenset()


def test_explicit_family_wins_over_kind_model_and_route() -> None:
    signals = normalize_request_signals(
        {
            "route": "embeddings",
            "model": "auto/code",
            "metadata": {"task_family": "Research", "task_kind": "refactor"},
        }
    )
    assert signals.family == "reasoning"
    assert signals.kind == "code"
    assert signals.route == "embeddings"


def test_kind_hint_falls_back_to_family_then_model_then_route() -> None:
    assert normalize_request_signals({"task_kind": "summarize"}).family == "summarization"
    assert normalize_request_signals({"model": "auto/compress"}).family == "compression"
    assert normalize_request_signals({"route": "embeddings"}).family == "embedding"
    assert normalize_request_signals({}).family == "general"


def test_metadata_precedes_top_level_before_raw_body() -> None:
    request = {
        "task_family": "top",
        "priority": "low",
        "raw_body": {"task_family": "body", "priority": "critical", "model": "auto/code"},
        "metadata": {"task_family": "meta"},
    }
    signals = normalize_request_signals(request)
    assert signals.family == "meta"
    assert signals.priority == "low"
    assert signals.model_family == "auto"


def test_bool_signals_are_coerced_deterministically() -> None:
    signals = normalize_request_signals(
        {"tools": [{"name": "shell"}], "local_only": "false", "metadata": {"tools": ""}}
    )
    assert signals.tools is True
    assert signals.local_only is False
    assert normalize_request_signals({"tools": [], "local_only": 1}).local_only is True


def test_mapping_and_attribute_requests_normalize_identically() -> None:
    mapping = {
        "route": "chat_completions",
        "model": "auto/review",
        "required_capabilities": ["json", "tool_use"],
        "priority": "repo_critical",
        "metadata": {"task_kind": "code_review"},
    }
    obj = SimpleNamespace(**mapping)
    assert normalize_request_signals(mapping) == normalize_request_signals(obj)


def test_real_router_request_is_supported_without_settings_or_io() -> None:
    request = RouterRequest(
        request_id="req-1",
        route="chat_completions",
        model="auto/code",
        priority=Priority.repo_critical,
        required_capabilities={"stream", "tool_use"},
        metadata={"task_family": "code_review"},
    )
    signals = normalize_request_signals(request)
    assert signals.family == "review"
    assert signals.priority == "repo_critical"
    assert signals.model_family == "auto"
    assert signals.capabilities == {"stream", "tool_use"}
    assert signals.local_only is False


def test_fingerprint_is_stable_across_input_order_and_capability_order() -> None:
    first = normalize_request_signals(
        {
            "metadata": {"task_family": "code", "task_kind": "refactor"},
            "required_capabilities": ["json", "tool_use"],
        }
    )
    second = normalize_request_signals(
        {
            "required_capabilities": {"tool_use", "json"},
            "metadata": {"task_kind": "refactor", "task_family": "code"},
        }
    )
    assert first == second
    assert first.fingerprint == second.fingerprint == classification_fingerprint(first)
    assert len(first.fingerprint) == 64

    changed = normalize_request_signals({**first.as_dict(), "family": "reasoning"})
    assert changed.fingerprint != first.fingerprint


def test_helpers_are_pure_and_never_mutate_inputs() -> None:
    request = {
        "metadata": {"task_family": "analysis"},
        "required_capabilities": ["json"],
        "tools": [{"name": "shell"}],
    }
    before = {"metadata": dict(request["metadata"]), "caps": list(request["required_capabilities"])}
    first = normalize_request_signals(request)

    assert normalize_request_signals(request) == first
    assert request["metadata"] == before["metadata"]
    assert request["required_capabilities"] == before["caps"]

    view = first.as_dict()
    view["family"] = "tampered"
    view["capabilities"].append("tampered")
    assert first.family == "reasoning"
    assert "tampered" not in first.capabilities


def test_malformed_and_unknown_inputs_never_raise() -> None:
    signals = normalize_request_signals(
        {
            "metadata": "not-a-mapping",
            "raw_body": None,
            "task_family": {"unexpected": "shape"},
            "required_capabilities": 17,
            "tools": "off",
        }
    )
    assert isinstance(signals, RequestClassification)
    assert signals.family == "unexpected_shape"
    assert signals.tools is False
    assert signals.capabilities == frozenset()
    assert normalize_request_signals(None).as_dict() == {
        "capabilities": [],
        "family": "general",
        "kind": "general",
        "local_only": False,
        "model_family": "",
        "priority": "",
        "route": "",
        "tools": False,
    }
