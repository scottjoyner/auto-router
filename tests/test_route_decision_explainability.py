"""Hermetic coverage for route-decision explainability.

The helpers in ``signal_registry`` turn a routing decision into readable detail
strings and preferred/avoid/blocked context signals. They depend only on their
inputs (the clock is patched here), so no provider, network, or credential is
involved.
"""

from types import SimpleNamespace

from auto_router import signal_registry
from auto_router.models import Priority, RouterRequest
from auto_router.signal_registry import (
    _decision_detail,
    _provider_scoped_model_id,
    _rejection_is_blocking,
    _slug,
    route_decision_signals,
)

# Far enough in the future that patched expiry keeps projected signals active.
FIXED_TIME = 2_000_000_000
SIX_HOURS = 6 * 60 * 60


def _patch_clock(monkeypatch) -> None:
    monkeypatch.setattr(signal_registry, "time", SimpleNamespace(time=lambda: FIXED_TIME))


def test_decision_detail_formats_chosen_and_candidate_explanations() -> None:
    assert _decision_detail(True, "fastest local", None) == "chosen · fastest local"
    assert _decision_detail(True, "fastest local", ["a", "b"]) == "chosen · fastest local"
    assert _decision_detail(False, "slower", ["a", "b"]) == "candidate · slower · 2 rejections"
    assert _decision_detail(False, None, None) == "candidate"
    assert _decision_detail(False, "   ", ["x"]) == "candidate · 1 rejections"
    assert _decision_detail(True, 0, None) == "chosen"


def test_rejection_is_blocking_requires_matching_target_and_blocking_token() -> None:
    assert _rejection_is_blocking(["Beelink/LFM2 quota unavailable"], "beelink", "lfm2")
    assert _rejection_is_blocking(["lmstudio-x1/qwen circuit open"], "lmstudio-x1", "qwen")
    assert _rejection_is_blocking(["x/y not allowed"], "x", "y")
    assert _rejection_is_blocking(["x/y blocked by policy"], "x", "y")
    assert not _rejection_is_blocking(None, "x", "y")
    assert not _rejection_is_blocking([], "x", "y")
    assert not _rejection_is_blocking(["x/y slow but usable"], "x", "y")
    assert not _rejection_is_blocking(["other/model blocked"], "x", "y")


def test_provider_scoped_model_id_normalizes_and_avoids_double_scoping() -> None:
    assert _provider_scoped_model_id("LmStudio-X1", "Qwen3.5") == "lmstudio-x1.qwen3.5"
    assert _provider_scoped_model_id("lmstudio", "lmstudio.qwen") == "lmstudio.qwen"
    assert _provider_scoped_model_id("  ", "Qwen") == "qwen"
    assert _provider_scoped_model_id("lmstudio", "") == "lmstudio"
    assert _provider_scoped_model_id("", "") == ""


def test_slug_is_stable_for_route_stage_provider_and_model_ids() -> None:
    assert _slug("Chat Completions / Final") == "chat-completions-final"
    assert _slug("  A_B--C  ") == "a-b-c"
    assert _slug("qwen3.5-0.8b") == "qwen3-5-0-8b"
    assert _slug("///") == "unknown"


def test_route_decision_signals_explain_chosen_candidate_and_blocked(monkeypatch) -> None:
    _patch_clock(monkeypatch)
    request = RouterRequest(
        request_id="req-explain",
        route="chat_completions",
        model="auto/fast",
        priority=Priority.interactive,
        task_id="task-42",
        agent_run_id="run-7",
        metadata={"task_id": "unused-task", "agent_run_id": "unused-run"},
        local_only=True,
        allow_cloud=False,
    )
    chosen = {
        "provider": "LmStudio-X1",
        "model": "qwen3.5-0.8b",
        "score": 0.92,
        "reason": "local only",
    }
    candidates = [
        {"provider": "lmstudio-x1", "model": "qwen3.5-0.8b", "score": 0.92, "reason": "local only"},
        {"provider": "Beelink", "model": "LFM2", "score": 0.4, "reason": "slower"},
        {"provider": "OptiPlex", "model": "llama", "score": 0.3, "reason": "busy"},
    ]
    rejections = ["beelink/lfm2 quota unavailable", "optiplex/llama busy"]

    signals = route_decision_signals(
        request=request,
        profile_name="local-fast",
        stage="final",
        chosen=chosen,
        candidates=candidates,
        rejections=rejections,
        node_id="x1-370",
    )

    assert signals
    assert {signal.source for signal in signals} == {"route_decision"}
    assert all(signal.expires_at == FIXED_TIME + SIX_HOURS for signal in signals)
    by_id = {signal.signal_id: signal for signal in signals}
    assert len(by_id) == len(signals), "projected signal ids must be unique"

    # Summary signals: preferred, strongest, always emitted for the chosen route.
    chosen_provider = by_id["route.chat-completions.final.lmstudio-x1.chosen.provider"]
    chosen_model = by_id["route.chat-completions.final.lmstudio-x1.qwen3-5-0-8b.chosen.model"]
    chosen_node = by_id["route.chat-completions.final.x1-370.chosen.node"]
    for signal in (chosen_provider, chosen_model, chosen_node):
        assert signal.signal_type == "preferred"
        assert signal.strength == 0.95
        assert signal.priority == 35
        assert signal.detail == "chosen · local only"
        assert signal.metadata["chosen"] is True
    assert chosen_provider.metadata["provider_id"] == "lmstudio-x1"
    assert chosen_model.metadata["model_id"] == "lmstudio-x1.qwen3.5-0.8b"
    assert chosen_provider.metadata["score"] == 0.92

    # The winning candidate matches case-insensitively and is preferred, not blocked.
    winning = by_id["route.chat-completions.final.lmstudio-x1.qwen3-5-0-8b.provider"]
    assert winning.signal_type == "preferred"
    assert winning.strength == 0.85
    assert winning.priority == 40
    assert winning.detail == "chosen · local only"
    assert winning.metadata["chosen"] is True

    # A rejection with a blocking token escalates the candidate to blocked.
    blocked = by_id["route.chat-completions.final.beelink.lfm2.provider"]
    assert blocked.signal_type == "blocked"
    assert blocked.is_blocking
    assert blocked.strength == 0.35
    assert blocked.detail == "candidate · slower · 2 rejections"
    assert blocked.metadata["chosen"] is False
    assert blocked.metadata["provider_id"] == "beelink"
    assert blocked.metadata["model_id"] == "beelink.lfm2"

    # A plain rejection without a blocking token stays merely avoid.
    avoided = by_id["route.chat-completions.final.optiplex.llama.model"]
    assert avoided.signal_type == "avoid"
    assert not avoided.is_blocking
    assert avoided.detail == "candidate · busy · 2 rejections"

    assert by_id["route.chat-completions.final.beelink.lfm2.node.x1-370"].signal_type == "blocked"

    metadata = chosen_provider.metadata
    assert metadata["request_id"] == "req-explain"
    assert metadata["route"] == "chat_completions"
    assert metadata["profile"] == "local-fast"
    assert metadata["stage"] == "final"
    assert metadata["task_id"] == "task-42"
    assert metadata["agent_run_id"] == "run-7"
    assert metadata["priority"] == "interactive"
    assert metadata["local_only"] is True
    assert metadata["allow_cloud"] is False
    assert metadata["node_id"] == "x1-370"
    assert metadata["candidate_count"] == 3
    assert metadata["rejection_count"] == 2
    assert metadata["reason"] == "local only"


def test_route_decision_signals_skips_empty_candidates_and_partial_chosen(monkeypatch) -> None:
    _patch_clock(monkeypatch)
    request = RouterRequest(request_id="req-partial", route="embeddings")

    signals = route_decision_signals(
        request=request,
        profile_name="default",
        stage="draft",
        chosen={"provider": "beelink"},
        candidates=[{"provider": "", "model": ""}, {"provider": "beelink"}],
        rejections=None,
    )

    ids = [signal.signal_id for signal in signals]
    assert ids
    assert all(".." not in signal_id for signal_id in ids)
    assert any(signal_id.endswith(".chosen.provider") for signal_id in ids)
    assert not any(signal_id.endswith(".chosen.model") for signal_id in ids)
    assert not any(".node." in signal_id for signal_id in ids)
    assert all(signal.metadata["rejection_count"] == 0 for signal in signals)
