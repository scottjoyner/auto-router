"""Hermetic contract tests for the mobile artifact-replica fence predicates.

These exercise ``mobile_artifact_request`` / ``mobile_artifact_matches`` from
``auto_router.policy`` in isolation, using only two in-memory pydantic models
with injected replica metadata. No mobile client, ProviderRegistry, HTTP
server, network, or database is involved. They pin the contract introduced by
base commit 61d9b2c (2026-11-28, "Fence mobile direct chat to selected
artifact replicas"), independently of the heavier PolicyEngine.plan test.
"""
from __future__ import annotations

import pytest

from auto_router.models import ModelConfig, RouterRequest
from auto_router.policy import mobile_artifact_matches, mobile_artifact_request

VALID_HANDLE = "model:v1:" + "a" * 32


def _request(metadata: dict) -> RouterRequest:
    return RouterRequest(request_id="mobile", route="chat_completions", metadata=metadata)


def _replica(fingerprint: str | None) -> ModelConfig:
    return ModelConfig(alias="replica", provider_model="replica", artifact_fingerprint=fingerprint)


def test_detection_depends_on_key_presence_not_value():
    # Either marker arms the fence, even when its value is None.
    assert mobile_artifact_request(_request({"assistx_mobile_model_handle": VALID_HANDLE}))
    assert mobile_artifact_request(_request({"assistx_artifact_fingerprint": "sha256:chosen"}))
    assert mobile_artifact_request(_request({"assistx_mobile_model_handle": None}))
    assert not mobile_artifact_request(_request({}))
    assert not mobile_artifact_request(_request({"other": "x"}))


def test_non_mobile_request_never_narrows():
    # Without a mobile marker the predicate accepts every replica; metadata
    # only ever narrows eligibility, it never broadens it.
    assert mobile_artifact_matches(_request({}), _replica("sha256:other"))
    assert mobile_artifact_matches(_request({}), _replica(None))


def test_verified_handle_with_matching_fingerprint_is_accepted():
    req = _request({"assistx_mobile_model_handle": VALID_HANDLE, "assistx_artifact_fingerprint": "sha256:chosen"})
    assert mobile_artifact_matches(req, _replica("sha256:chosen"))
    upper_hex = _request({"assistx_mobile_model_handle": "model:v1:" + "0123456789abcdef" * 2, "assistx_artifact_fingerprint": "sha256:chosen"})
    assert mobile_artifact_matches(upper_hex, _replica("sha256:chosen"))


@pytest.mark.parametrize("handle", [
    None,
    123,
    "",
    "model:v1:" + "A" * 32,        # uppercase hex is not accepted
    "model:v1:" + "a" * 31,        # too short
    "model:v1:" + "a" * 33,        # too long
    "model:v1:" + "g" * 32,        # non-hex
    "model:v2:" + "a" * 32,        # wrong version
    "model:v1:" + "a" * 32 + "x",  # trailing junk
])
def test_invalid_handle_rejects_even_with_matching_fingerprint(handle):
    req = _request({"assistx_mobile_model_handle": handle, "assistx_artifact_fingerprint": "sha256:chosen"})
    assert not mobile_artifact_matches(req, _replica("sha256:chosen"))


@pytest.mark.parametrize("fingerprint", [None, "", "   ", 7])
def test_missing_blank_or_non_string_fingerprint_rejects(fingerprint):
    req = _request({"assistx_mobile_model_handle": VALID_HANDLE, "assistx_artifact_fingerprint": fingerprint})
    assert not mobile_artifact_matches(req, _replica("sha256:chosen"))


def test_fingerprint_alone_does_not_grant_authority_without_valid_handle():
    # The marker set does not confer routing authority on its own.
    req = _request({"assistx_artifact_fingerprint": "sha256:chosen"})
    assert not mobile_artifact_matches(req, _replica("sha256:chosen"))


@pytest.mark.parametrize("actual,requested", [
    ("sha256:chosen", "sha256:chosen"),      # exact
    ("SHA256:CHOSEN", "sha256:chosen"),      # case-insensitive
    ("  sha256:chosen  ", "sha256:chosen"),  # surrounding whitespace tolerated
])
def test_fingerprint_match_is_case_insensitive_and_stripped(actual, requested):
    req = _request({"assistx_mobile_model_handle": VALID_HANDLE, "assistx_artifact_fingerprint": requested})
    assert mobile_artifact_matches(req, _replica(actual))


def test_mismatched_or_missing_replica_artifact_is_rejected():
    req = _request({"assistx_mobile_model_handle": VALID_HANDLE, "assistx_artifact_fingerprint": "sha256:chosen"})
    assert not mobile_artifact_matches(req, _replica("sha256:other"))
    assert not mobile_artifact_matches(req, _replica(None))
