"""Hermetic unit coverage for the pure privacy-marker helpers in policy.py."""

from __future__ import annotations

import pytest

from auto_router.policy import privacy_forces_local, request_privacy_class


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({}, "unknown"),
        ({"privacy": ""}, "unknown"),
        ({"data_class": "  INTERNAL  "}, "internal"),
        ({"privacy": "  Private ", "data_class": "public"}, "private"),
        ({"privacy": None, "data_class": "local_only"}, "local_only"),
        ({"privacy": "PUBLIC"}, "public"),
    ],
)
def test_request_privacy_class_normalization_and_precedence(metadata: dict, expected: str) -> None:
    assert request_privacy_class(metadata) == expected


@pytest.mark.parametrize(
    "privacy",
    [
        "private",
        "personal",
        "internal",
        "secret",
        "secrets",
        "sensitive",
        "local_only",
        "  PRIVATE  ",
    ],
)
def test_sensitive_privacy_classes_force_local(privacy: str) -> None:
    assert privacy_forces_local({"privacy": privacy}) is True


@pytest.mark.parametrize("privacy", ["public", "cloud_allowed", "unknown", ""])
def test_non_sensitive_privacy_classes_allow_cloud(privacy: str) -> None:
    assert privacy_forces_local({"privacy": privacy}) is False


def test_data_class_fallback_forces_local() -> None:
    assert privacy_forces_local({"data_class": "Internal"}) is True


@pytest.mark.parametrize("model", ["auto/private", "auto/local", "auto/sophia"])
def test_sensitive_model_prefix_forces_local_even_for_public_privacy(model: str) -> None:
    assert privacy_forces_local({"privacy": "public"}, model=model) is True


@pytest.mark.parametrize("model", [None, "", "local/chat", "cloud/chat", "auto/general"])
def test_other_model_names_do_not_force_local(model: str | None) -> None:
    assert privacy_forces_local({"privacy": "public"}, model=model) is False


@pytest.mark.parametrize(
    "key", ["sensitive", "voice_auth", "enrollment_sample", "private_data", "secrets"]
)
def test_truthy_sensitive_metadata_keys_force_local(key: str) -> None:
    assert privacy_forces_local({key: True}) is True


@pytest.mark.parametrize(
    "key", ["sensitive", "voice_auth", "enrollment_sample", "private_data", "secrets"]
)
@pytest.mark.parametrize("value", [False, None, 0, ""])
def test_falsy_sensitive_metadata_keys_allow_cloud(key: str, value: object) -> None:
    assert privacy_forces_local({key: value}) is False


@pytest.mark.parametrize(
    "metadata",
    [
        {"markers": ["private"]},
        {"tags": ["  SECRET  "]},
        {"markers": "Voice_Auth"},
        {"markers": ["public", " Credentials "]},
        {"markers": [], "tags": ["internal_docs"]},
    ],
)
def test_sensitive_markers_and_tags_force_local(metadata: dict) -> None:
    assert privacy_forces_local(metadata) is True


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"markers": ["public", "chat"]},
        {"tags": ["", "  "]},
        {"markers": ["public"], "tags": ["private"]},
        {"markers": {"private": True}},
        {"markers": 7},
    ],
)
def test_non_sensitive_markers_allow_cloud(metadata: dict) -> None:
    assert privacy_forces_local(metadata) is False
