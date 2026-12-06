"""Hermetic tests for the mobile artifact routing fence predicates.

The fence landed with the deployed router release (base b2854e8, "Fence mobile
model artifact routing on deployed router release"). Its two decision helpers
are pure: they read request metadata and a ModelConfig only. These tests inject
that metadata directly -- no provider registry, policy engine, live fleet,
mobile runtime, network, or database -- so they lock the fail-closed contract
without depending on any host's deployment.
"""
from __future__ import annotations

import pytest

from auto_router.models import ModelConfig, RouterRequest
from auto_router.policy import mobile_artifact_matches, mobile_artifact_request

HANDLE = "model:v1:" + "a" * 32
FINGERPRINT = "sha256:chosen"
BOTH = {
    "assistx_mobile_model_handle": HANDLE,
    "assistx_artifact_fingerprint": FINGERPRINT,
}


def _request(metadata: dict | None = None) -> RouterRequest:
    return RouterRequest(request_id="mobile", route="chat_completions", metadata=metadata or {})


def _model(fingerprint: str | None = FINGERPRINT) -> ModelConfig:
    return ModelConfig(alias="m", provider_model="m", artifact_fingerprint=fingerprint)


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({}, False),
        (None, False),
        ({"unrelated": "x"}, False),
        ({"assistx_mobile_model_handle": HANDLE}, True),
        ({"assistx_artifact_fingerprint": FINGERPRINT}, True),
        # Presence arms the fence even with a bad value; matching fails closed.
        ({"assistx_mobile_model_handle": None}, True),
    ],
)
def test_mobile_artifact_request_is_presence_based(metadata, expected) -> None:
    assert mobile_artifact_request(_request(metadata)) is expected


def test_no_mobile_metadata_never_narrows_eligibility() -> None:
    # The predicate must be a no-op for ordinary requests, even when the model
    # has no artifact fingerprint of its own.
    assert mobile_artifact_matches(_request({}), _model(None)) is True


@pytest.mark.parametrize(
    ("metadata", "model_fingerprint", "expected"),
    [
        (BOTH, FINGERPRINT, True),
        # Comparison is whitespace/case tolerant on the fingerprint only.
        (BOTH, "  SHA256:CHOSEN  ", True),
        (BOTH, "sha256:other", False),
        (BOTH, None, False),
        (BOTH, "", False),
        # Either key alone arms but cannot satisfy the fence.
        ({"assistx_mobile_model_handle": HANDLE}, FINGERPRINT, False),
        ({"assistx_artifact_fingerprint": FINGERPRINT}, FINGERPRINT, False),
        # Handle must be a well-formed lowercase model:v1 32-hex string.
        ({**BOTH, "assistx_mobile_model_handle": "bad"}, FINGERPRINT, False),
        ({**BOTH, "assistx_mobile_model_handle": HANDLE.upper()}, FINGERPRINT, False),
        ({**BOTH, "assistx_mobile_model_handle": HANDLE[:-1]}, FINGERPRINT, False),
        ({**BOTH, "assistx_mobile_model_handle": 42}, FINGERPRINT, False),
        # Fingerprint must be a non-blank string.
        ({**BOTH, "assistx_artifact_fingerprint": "  "}, FINGERPRINT, False),
        ({**BOTH, "assistx_artifact_fingerprint": None}, FINGERPRINT, False),
    ],
)
def test_mobile_artifact_matches_fails_closed(metadata, model_fingerprint, expected) -> None:
    assert mobile_artifact_matches(_request(metadata), _model(model_fingerprint)) is expected
