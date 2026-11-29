"""Hermetic tests for pure model alias normalization.

Only in-memory strings/mappings are used: no settings, files, env vars,
providers, clock or network. Inputs are also checked for mutation.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from auto_router.model_alias_normalization import (
    alias_keys,
    build_alias_index,
    canonical_alias,
    normalize_alias_list,
    resolve_model_alias,
)


def _record(**overrides: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "model_id": "lmstudio-r2d2.model-a",
        "alias": "Fast A",
        "name": "local/model-a",
        "provider": "lmstudio-r2d2",
        "provider_model": "model-a",
        "aliases": ["fast-a", "LOCAL/MODEL-A"],
    }
    record.update(overrides)
    return record


def test_canonical_alias_normalizes_case_whitespace_and_slash() -> None:
    assert canonical_alias("  Qwen2.5-Coder  ") == "qwen2.5-coder"
    assert canonical_alias("auto/Summary/") == "auto/summary"
    assert canonical_alias("local\t model") == "local model"
    assert canonical_alias("provider.model") == "provider.model"


def test_canonical_alias_empty_for_none_and_containers() -> None:
    assert canonical_alias(None) == ""
    assert canonical_alias("  ") == ""
    for value in ([], {}, (), {"x": 1}):
        assert canonical_alias(value) == ""


def test_normalize_alias_list_dedupes_preserving_first_spelling() -> None:
    assert normalize_alias_list(["Fast A", " fast  a ", "B", None, "b"]) == (
        "fast a",
        "b",
    )
    assert normalize_alias_list("not-a-list") == ()


def test_alias_keys_include_provider_scoped_forms() -> None:
    keys = alias_keys(_record())
    assert "fast a" in keys
    assert "lmstudio-r2d2.fast a" in keys
    assert "lmstudio-r2d2.fast-a" in keys
    assert "local/model-a" in keys
    assert "lmstudio-r2d2.model-a" in keys
    # Already scoped ids are not double-prefixed.
    assert "lmstudio-r2d2.lmstudio-r2d2.model-a" not in keys


def test_build_alias_index_first_record_wins_and_skips_invalid_rows() -> None:
    first = _record(alias="Fast A")
    second = _record(alias="fast a", model_id="other.model-b")
    index = build_alias_index([first, None, second, 42])  # type: ignore[list-item]
    assert index["fast a"] is first
    assert index["lmstudio-r2d2.fast a"] is first
    assert index["fast-a"] is first
    assert index["other.model-b"] is second


def test_resolve_model_alias_is_case_insensitive_and_ignores_unknown() -> None:
    record = _record()
    index = build_alias_index([record])
    for key in ("  FAST  A ", "local/MODEL-A", "lmstudio-r2d2.fast-a", "model-a"):
        assert resolve_model_alias(index, key) is record
    assert resolve_model_alias(index, "missing") is None
    assert resolve_model_alias(index, None) is None


def test_helpers_do_not_mutate_inputs() -> None:
    records = [_record()]
    before = deepcopy(records)
    values = ["Fast A", "fast a", None]
    values_before = deepcopy(values)
    build_alias_index(records)
    alias_keys(records[0])
    normalize_alias_list(values)
    assert records == before
    assert values == values_before
