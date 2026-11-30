from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from auto_router import claim_fence
from auto_router.claim_fence import (
    ExecutorClaimFenceError,
    _executor_metadata,
    assert_executor_claim_current,
)


class _Projection:
    generation = 9

    @staticmethod
    def is_fresh() -> bool:
        return True


class _Response:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _Client:
    response = None
    observed = {}

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, url, headers=None):
        type(self).observed = {"url": url, "headers": headers}
        return type(self).response


def _request(**metadata):
    return SimpleNamespace(metadata=metadata)


def _state():
    return SimpleNamespace(
        runtime_projection_manager=SimpleNamespace(current=_Projection())
    )


def _active_payload(**overrides):
    payload = {
        "active": True,
        "task_id": "task-1",
        "claim_id": "claim-1",
        "agent_id": "hermes-test",
        "projection_generation": 9,
        "lease_expires_at_ts": int(time.time() * 1000) + 60_000,
    }
    payload.update(overrides)
    return payload


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv(
        "AUTO_ROUTER_EXECUTOR_CLAIM_STATUS_URL",
        "http://assistx.test",
    )
    monkeypatch.setenv(
        "AUTO_ROUTER_ASSISTX_EXECUTOR_SERVICE_TOKEN",
        "router-claim-secret",
    )
    monkeypatch.setattr(claim_fence.httpx, "AsyncClient", _Client)
    _Client.observed = {}


@pytest.mark.asyncio
async def test_active_claim_passes_and_uses_service_credential():
    _Client.response = _Response(200, _active_payload())
    await assert_executor_claim_current(
        _request(
            assistx_executor={
                "task_id": "task-1",
                "claim_id": "claim-1",
                "agent_id": "hermes-test",
                "projection_generation": 9,
            }
        ),
        _state(),
    )
    assert _Client.observed["url"].endswith(
        "/api/executor/claims/task-1/status"
    )
    assert _Client.observed["headers"] == {
        "Authorization": "Bearer router-claim-secret"
    }


@pytest.mark.asyncio
async def test_revoked_or_replaced_claim_fails_closed():
    _Client.response = _Response(200, _active_payload(active=False, reason="lease_expired"))
    with pytest.raises(ExecutorClaimFenceError, match="lease_expired"):
        await assert_executor_claim_current(
            _request(
                assistx_executor={
                    "task_id": "task-1",
                    "claim_id": "claim-1",
                    "agent_id": "hermes-test",
                    "projection_generation": 9,
                }
            ),
            _state(),
        )

    _Client.response = _Response(200, _active_payload(claim_id="claim-2"))
    with pytest.raises(ExecutorClaimFenceError, match="no longer matches"):
        await assert_executor_claim_current(
            _request(
                assistx_executor={
                    "task_id": "task-1",
                    "claim_id": "claim-1",
                    "agent_id": "hermes-test",
                    "projection_generation": 9,
                }
            ),
            _state(),
        )


@pytest.mark.asyncio
async def test_internal_assistx_service_metadata_cannot_bypass_claim_lookup(monkeypatch):
    monkeypatch.delenv("AUTO_ROUTER_EXECUTOR_CLAIM_STATUS_URL", raising=False)
    monkeypatch.delenv("AUTO_ROUTER_ASSISTX_EXECUTOR_SERVICE_TOKEN", raising=False)
    with pytest.raises(ExecutorClaimFenceError, match="untrusted service identity"):
        await assert_executor_claim_current(
            _request(assistx_service={"authenticated": True}), _state()
        )
    assert _Client.observed == {}


@pytest.mark.asyncio
async def test_forged_service_metadata_denied_even_with_executor_claim():
    with pytest.raises(ExecutorClaimFenceError, match="untrusted service identity"):
        await assert_executor_claim_current(
            _request(
                assistx_service={"authenticated": True},
                assistx_executor={
                    "task_id": "task-1", "claim_id": "claim-1", "agent_id": "hermes",
                    "projection_generation": 9,
                },
            ), _state()
        )
    assert _Client.observed == {}


@pytest.mark.asyncio
async def test_missing_executor_lineage_fails_closed():
    with pytest.raises(ExecutorClaimFenceError, match="lineage is missing"):
        await assert_executor_claim_current(_request(), _state())


def test_executor_metadata_returns_lineage_mapping_verbatim():
    """The helper selects the lineage mapping; it does not copy or reshape it."""

    lineage = {
        "task_id": "task-9",
        "claim_id": "claim-9",
        "agent_id": "hermes-r67",
        "projection_generation": 9,
        "nested": {"values": [1, 2]},
    }
    request = SimpleNamespace(metadata={"route": "chat_completions", "assistx_executor": lineage})

    extracted = _executor_metadata(request)

    assert extracted is lineage
    assert extracted["nested"] == {"values": [1, 2]}
    assert "route" not in extracted


@pytest.mark.parametrize("metadata", [None, [], "assistx_executor", 7])
def test_executor_metadata_fails_closed_on_non_mapping_request_metadata(metadata):
    with pytest.raises(ExecutorClaimFenceError, match="lineage is missing"):
        _executor_metadata(SimpleNamespace(metadata=metadata))


def test_executor_metadata_fails_closed_without_metadata_attribute():
    with pytest.raises(ExecutorClaimFenceError, match="lineage is missing"):
        _executor_metadata(object())


@pytest.mark.parametrize("lineage", [None, "claim-token", [], 7])
def test_executor_metadata_fails_closed_on_non_mapping_lineage(lineage):
    with pytest.raises(ExecutorClaimFenceError, match="lineage is missing"):
        _executor_metadata(_request(assistx_executor=lineage))


@pytest.mark.parametrize("service_value", [None, False, {}, ""])
def test_executor_metadata_rejects_service_key_by_presence_not_value(service_value):
    """Any 'assistx_service' key is untrusted, even a blank or falsy value."""

    with pytest.raises(ExecutorClaimFenceError, match="untrusted service identity"):
        _executor_metadata(_request(assistx_service=service_value))
