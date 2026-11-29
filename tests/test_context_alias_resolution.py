"""Hermetic coverage for ContextSnapshot's pure alias/canonical-target helpers.

These helpers are the registry projection layer used by signal hydration and
model/provider lookup. They read only in-memory snapshot data: no settings,
no network, no provider APIs, no clock-dependent assertions.
"""

from auto_router.context import (
    ContextModel,
    ContextNode,
    ContextProvider,
    ContextSignal,
    ContextSnapshot,
)


def _snapshot() -> ContextSnapshot:
    return ContextSnapshot(
        nodes=[ContextNode(node_id="X1-370", display_name="X1")],
        providers=[
            ContextProvider(
                provider="lmstudio-r2d2",
                aliases=["r2d2-lm", "R2D2"],
                models=[
                    ContextModel(
                        model_id="lmstudio-r2d2.model-a",
                        name="local/model-a",
                        provider="lmstudio-r2d2",
                        provider_model="model-a",
                        aliases=["fast-a", "local/model-a"],
                        priority=10,
                    )
                ],
            )
        ],
        signals=[
            ContextSignal(signal_id="provider-alias", target_type="provider", target_id="r2d2-lm", signal_type="preferred"),
            ContextSignal(signal_id="model-alias", target_type="model", target_id="fast-a", signal_type="avoid"),
            ContextSignal(signal_id="node-case", target_type="node", target_id="x1-370", signal_type="preferred"),
            ContextSignal(signal_id="service-unknown", target_type="service", target_id=" Some.Service ", signal_type="preferred"),
        ],
    )


def test_provider_alias_resolves_to_canonical_registry_name() -> None:
    snapshot = _snapshot()

    provider = snapshot.provider_for("  R2D2  ")
    assert provider is not None
    assert provider.provider == "lmstudio-r2d2"
    assert snapshot.canonical_provider_name(" r2d2-lm ") == "lmstudio-r2d2"
    assert snapshot.canonical_provider_name("lmstudio-r2d2") == "lmstudio-r2d2"
    assert snapshot.canonical_provider_name(" Unknown.Provider ") == "unknown.provider"


def test_model_alias_resolves_to_canonical_model_id() -> None:
    snapshot = _snapshot()
    keys = (
        "fast-a",
        "FAST-A",
        "lmstudio-r2d2.fast-a",
        "local/model-a",
        "lmstudio-r2d2.local/model-a",
        "model-a",
        "lmstudio-r2d2.model-a",
    )

    for key in keys:
        model = snapshot.model_for(key)
        assert model is not None, key
        assert model.model_id == "lmstudio-r2d2.model-a"
        assert snapshot.canonical_model_id(key) == "lmstudio-r2d2.model-a"

    assert snapshot.model_for("missing-model") is None
    assert snapshot.canonical_model_id("  Unknown.Model  ") == "unknown.model"


def test_node_canonical_id_matches_case_insensitively_and_preserves_registry_casing() -> None:
    snapshot = _snapshot()

    assert snapshot.canonical_node_id("  x1-370 ") == "X1-370"
    # Unknown targets are stripped but keep their original casing.
    assert snapshot.canonical_node_id("  Other-Node  ") == "Other-Node"


def test_canonical_signal_target_dispatches_by_target_type() -> None:
    snapshot = _snapshot()

    assert snapshot.canonical_signal_target(" Provider ", "R2D2-LM") == "lmstudio-r2d2"
    assert snapshot.canonical_signal_target("MODEL", "fast-a") == "lmstudio-r2d2.model-a"
    assert snapshot.canonical_signal_target("node", "x1-370") == "X1-370"
    assert snapshot.canonical_signal_target("service", "  Some.Service  ") == "some.service"


def test_signal_lookups_follow_aliases_to_canonical_targets() -> None:
    snapshot = _snapshot()

    assert [item.signal_id for item in snapshot.signals_for_provider("R2D2-LM")] == ["provider-alias"]
    assert [item.signal_id for item in snapshot.signals_for_model("FAST-A")] == ["model-alias"]
    assert [item.signal_id for item in snapshot.signals_for_node("x1-370")] == ["node-case"]
    assert [item.signal_id for item in snapshot.signals_for("service", " SOME.SERVICE ")] == ["service-unknown"]


def test_model_index_resolves_colliding_aliases_deterministically() -> None:
    snapshot = ContextSnapshot(
        models=[
            ContextModel(
                model_id="p.high",
                name="shared",
                provider="p-high",
                provider_model="m",
                aliases=["shared-alias"],
                priority=10,
            ),
            ContextModel(
                model_id="p.low",
                name="shared",
                provider="p-low",
                provider_model="m",
                aliases=["shared-alias"],
                priority=90,
            ),
        ]
    )

    # First match in priority order wins; the cache is built once and reused.
    assert snapshot.model_for("shared-alias").model_id == "p.high"
    assert snapshot.model_for("shared").model_id == "p.high"
    assert snapshot.model_for("SHARED-ALIAS").model_id == "p.high"
