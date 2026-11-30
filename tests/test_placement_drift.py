"""Hermetic tests for pure placement-drift planning.

Only plain dicts, lists and immutable records are used: no network, settings,
environment, clock, filesystem or runtime health is involved.
"""

from __future__ import annotations

from copy import deepcopy

from auto_router.placement_drift import (
    NodeState,
    observe_nodes,
    plan_drift,
    swappable_providers,
)


def test_observe_nodes_reads_loaded_instances_and_catalog() -> None:
    nodes = observe_nodes(
        {
            "node-a": {
                "endpoint": " http://127.0.0.1:1234/v1/ ",
                "ok": True,
                "models": [
                    {"id": "model-a", "raw": {"loaded_instances": [{"id": "1"}]}, "endpoint": "http://unused"},
                    {"id": "model-b", "raw": {"loaded_instances": []}},
                    {"id": "model-c", "loaded": True},
                    {"id": "model-d", "loaded": "false"},
                    "ignored",
                ],
            }
        }
    )
    node = nodes["node-a"]
    assert node.endpoint == "http://127.0.0.1:1234"
    assert node.loaded == frozenset({"model-a", "model-c"})
    assert node.available == frozenset({"model-a", "model-b", "model-c", "model-d"})
    assert node.reachable


def test_observe_nodes_accepts_lists_explicit_keys_and_node_states() -> None:
    nodes = observe_nodes(
        [
            {
                "provider": "node-b",
                "base_url": "http://b:1234/v1",
                "ok": False,
                "loaded": ["b/one"],
            },
            {"name": "", "models": []},
            NodeState("node-c", "http://c", frozenset({"c/one"}), frozenset({"c/one"}), True),
            42,
        ]
    )
    assert set(nodes) == {"node-b", "node-c"}
    assert nodes["node-b"].endpoint == "http://b:1234"
    assert not nodes["node-b"].reachable
    assert nodes["node-b"].loaded == frozenset({"b/one"})
    assert nodes["node-c"].loaded == frozenset({"c/one"})
    assert observe_nodes("not-a-collection") == {}


def test_swappable_providers_merges_profiles_and_comma_overrides() -> None:
    result = swappable_providers(
        {
            "alpha": {"autoload": True},
            "beta": {"swappable": "yes"},
            "gamma": {"autoload": False},
            "delta": "not-a-profile",
        },
        ["gamma, epsilon", "alpha", "", 17],
    )
    assert result == frozenset({"alpha", "beta", "gamma", "epsilon", "17"})
    assert swappable_providers() == frozenset()


def test_plan_drift_classifies_reasons_and_orders_by_priority() -> None:
    desired = [
        {"provider": "node-a", "model_key": "low", "priority": 10, "usecase": "review"},
        {"provider": "node-a", "model_key": "high", "priority": 90},
        {"provider": "node-a", "model_key": "gone", "priority": 80},
        {"provider": "node-a", "model_key": "resident", "priority": 70},
        {"provider": "offline", "model_key": "x", "priority": 60},
        {"provider": "unknown", "model_key": "y", "priority": 50},
        {"provider": "node-a", "model_key": "high", "priority": 40},
    ]
    observed = {
        "node-a": {
            "ok": True,
            "models": [
                {"id": "resident", "loaded_instances": [1]},
                {"id": "high"},
                {"id": "low"},
            ],
        },
        "offline": {"ok": False, "models": [{"id": "x"}]},
    }
    original_desired, original_observed = deepcopy(desired), deepcopy(observed)
    plan = plan_drift(desired, observed, swappable=["node-a"])
    assert desired == original_desired and observed == original_observed
    assert [item.model_key for item in plan.loads] == ["high", "x", "y", "low"]
    assert [item.reason for item in plan.loads] == [
        "not_loaded",
        "unreachable",
        "missing_node",
        "not_loaded",
    ]
    assert plan.loads[0].swappable and plan.loads[3].swappable
    assert not plan.loads[1].swappable
    assert plan.satisfied == frozenset({"node-a|resident"})
    assert [item.model_key for item in plan.skips] == ["gone"]
    assert plan.skips[0].reason == "absent_from_catalog"
    assert plan.load_keys[3] == "node-a|low" and plan.skip_keys == ("node-a|gone",)


def test_plan_drift_is_order_independent_and_handles_empty_inputs() -> None:
    desired = [
        {"provider": "b", "model_key": "m", "priority": 5},
        {"provider": "a", "model_key": "m", "priority": 5},
        {"provider": "b", "model_key": "a", "priority": 5},
    ]
    forward = plan_drift(desired, {}, profiles={"a": {"autoload": True}})
    backward = plan_drift(list(reversed(desired)), {}, profiles={"a": {"autoload": True}})
    assert forward == backward
    assert forward.load_keys == ("a|m", "b|a", "b|m")
    assert [item.swappable for item in forward.loads] == [True, False, False]
    empty = plan_drift(None, None)
    assert empty.loads == () and empty.skips == () and not empty.satisfied
    assert plan_drift("invalid", {"n": 5}).load_keys == ()
