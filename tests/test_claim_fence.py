from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from auto_router import claim_fence
from auto_router.claim_fence import (
    ExecutorClaimFenceError,
    ExecutorClaimFenceUnavailable,
    assert_executor_claim_current,
    fetch_active_claim_status,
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
        type(self).last_kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, url, headers=None):
        type(self).observed = {"url": url, "headers": headers, "kwargs": type(self).last_kwargs}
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
    _Client.last_kwargs = {}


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


@pytest.mark.asyncio
async def test_strict_owner_lookup_uses_pinned_https_without_proxy_or_redirects(
    monkeypatch, tmp_path,
):
    ca = tmp_path / "assistx-ca.pem"
    ca.write_text("test-ca-only\\n")
    monkeypatch.setenv("AUTO_ROUTER_REQUIRE_OWNER_BINDING", "true")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_CLAIM_STATUS_URL", "https://assistx.test")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_CLAIM_CA_FILE", str(ca))
    _Client.response = _Response(200, _active_payload(
        owner_issuer="tailscale", owner_subject="agent@example.invalid"
    ))
    payload = await fetch_active_claim_status({
        "task_id": "task-1", "claim_id": "claim-1", "agent_id": "hermes-test",
        "projection_generation": 9, "owner_issuer": "tailscale",
        "owner_subject": "agent@example.invalid",
    }, require_https=True)
    assert payload["owner_subject"] == "agent@example.invalid"
    assert _Client.observed["url"].startswith("https://assistx.test/")
    assert _Client.observed["kwargs"]["verify"] == str(ca)
    assert _Client.observed["kwargs"]["trust_env"] is False
    assert _Client.observed["kwargs"]["follow_redirects"] is False


@pytest.mark.asyncio
async def test_strict_owner_lookup_rejects_http_and_missing_ca_before_network(monkeypatch):
    monkeypatch.setenv("AUTO_ROUTER_REQUIRE_OWNER_BINDING", "true")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_CLAIM_STATUS_URL", "http://assistx.test")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_CLAIM_CA_FILE", "/not/used/ca.pem")
    with pytest.raises(ExecutorClaimFenceUnavailable, match="requires HTTPS"):
        await fetch_active_claim_status({
            "task_id": "task-1", "claim_id": "claim-1", "agent_id": "hermes-test",
            "projection_generation": 9,
        }, require_https=True)
    assert _Client.observed == {}
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_CLAIM_STATUS_URL", "https://assistx.test")
    monkeypatch.delenv("AUTO_ROUTER_EXECUTOR_CLAIM_CA_FILE")
    with pytest.raises(ExecutorClaimFenceUnavailable, match="pinned AssistX CA"):
        await fetch_active_claim_status({
            "task_id": "task-1", "claim_id": "claim-1", "agent_id": "hermes-test",
            "projection_generation": 9,
        }, require_https=True)
    assert _Client.observed == {}


@pytest.mark.asyncio
async def test_strict_owner_lookup_rejects_redirect_and_live_owner_mismatch(
    monkeypatch, tmp_path,
):
    ca = tmp_path / "assistx-ca.pem"
    ca.write_text("test-ca-only\\n")
    monkeypatch.setenv("AUTO_ROUTER_REQUIRE_OWNER_BINDING", "true")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_CLAIM_STATUS_URL", "https://assistx.test")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_CLAIM_CA_FILE", str(ca))
    identity = {
        "task_id": "task-1", "claim_id": "claim-1", "agent_id": "hermes-test",
        "projection_generation": 9, "owner_issuer": "tailscale",
        "owner_subject": "alice@example.invalid",
    }
    _Client.response = _Response(302, {"active": True})
    with pytest.raises(ExecutorClaimFenceUnavailable, match="HTTP 302"):
        await fetch_active_claim_status(identity, require_https=True)
    _Client.response = _Response(200, _active_payload(
        owner_issuer="tailscale", owner_subject="bob@example.invalid"
    ))
    with pytest.raises(ExecutorClaimFenceError, match="owner no longer matches"):
        await fetch_active_claim_status(identity, require_https=True)
