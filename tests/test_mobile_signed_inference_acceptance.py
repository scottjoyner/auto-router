"""Exercise actual projection, admission, middleware and claim-fence components.

Only synthetic signing keys/claims are used. The provider is a test transport
unless explicitly opted into the two known loopback model endpoints.
"""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from test_executor_auth import _token
from test_runtime_projection_v2 import (
    configure_key,
    install_manager_fixtures,
    provider,
    sign_document,
)

from auto_router import claim_fence
from auto_router.executor_auth import ExecutorInferenceAuthMiddleware
from auto_router.models import ProviderCandidate, RouterRequest
from auto_router.providers import OpenAICompatibleProvider
from auto_router.runtime_projection_v2 import RuntimeProjectionManager


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["accepted", "revoked", "wrong-model", "stale", "strict-owner"])
async def test_signed_projection_and_claim_acceptance(monkeypatch, mode):
    await exercise(monkeypatch, mode)


async def exercise(monkeypatch, mode, *, live_port=None, live_model=None):
    signer = Ed25519PrivateKey.generate()
    configure_key(monkeypatch, signer)
    install_manager_fixtures(monkeypatch)
    public = (
        signer.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    for name in (
        "AUTO_ROUTER_EXECUTOR_VERIFY_KEY_FILE",
        "AUTO_ROUTER_RUNTIME_PROJECTION_VERIFY_KEY_FILE",
        "AUTO_ROUTER_INTERNAL_SERVICE_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_VERIFY_KEY_PEM", public)
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_KEY_ID", "test-key")
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_AUTH_REQUIRED", "true")
    monkeypatch.setenv(
        "AUTO_ROUTER_REQUIRE_OWNER_BINDING", "true" if mode == "strict-owner" else "false"
    )
    monkeypatch.setenv("AUTO_ROUTER_EXECUTOR_CLAIM_STATUS_URL", "http://claim.test.invalid")
    monkeypatch.setenv("AUTO_ROUTER_ASSISTX_EXECUTOR_SERVICE_TOKEN", "synthetic-service-token")
    item = provider()
    alias = "local/acceptance"
    runtime_model = live_model or "synthetic-model"
    endpoint = f"http://127.0.0.1:{live_port}/v1" if live_port else "http://127.0.0.1:19999/v1"
    model = item.models[0].model_copy(update={"alias": alias, "provider_model": runtime_model})
    item = item.model_copy(
        update={"base_url": endpoint, "access_urls": [endpoint], "models": [model]}
    )
    state = SimpleNamespace(agents=SimpleNamespace(), policies=SimpleNamespace())
    manager = RuntimeProjectionManager(state)
    state.runtime_projection_manager = manager
    now_ms = int(time.time() * 1000)
    result = await manager.apply(
        sign_document(
            signer,
            generation=4,
            item=item,
            generated_at_ms=now_ms,
            expires_at_ms=now_ms + 60_000,
        )
    )
    assert result["applied"] is True
    assert manager.current is not None
    config = state.providers.enabled()[0]
    candidate = ProviderCandidate(provider=config, model=config.models[0])
    assert candidate.model.provider_model == runtime_model

    counts = {"claim_checks": 0, "provider_calls": 0}

    def claim_response(request):
        assert str(request.url) == "http://claim.test.invalid/api/executor/claims/task-1/status"
        assert request.headers["Authorization"] == "Bearer synthetic-service-token"
        counts["claim_checks"] += 1
        return httpx.Response(
            200,
            json={
                "active": mode != "revoked",
                "reason": "synthetic revoked",
                "task_id": "task-1",
                "claim_id": "claim-1",
                "agent_id": "hermes-test",
                "projection_generation": 4,
                "lease_expires_at_ts": int(time.time() * 1000) + 30_000,
            },
        )

    def claim_client(**kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(claim_response), **kwargs)

    monkeypatch.setattr(
        claim_fence,
        "httpx",
        SimpleNamespace(
            AsyncClient=claim_client,
            HTTPError=httpx.HTTPError,
        ),
    )

    def provider_response(request):
        body = json.loads(request.content)
        assert body["model"] == runtime_model
        assert "authorization" not in request.headers
        assert "metadata" not in body
        return httpx.Response(
            200,
            json={
                "model": runtime_model,
                "choices": [{"message": {"content": "96"}}],
                "usage": {"prompt_tokens": 18, "completion_tokens": 2, "total_tokens": 20},
            },
        )

    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def completion(request: Request):
        payload = await request.json()
        metadata = payload["metadata"]
        lineage = metadata["assistx_executor"]
        assert lineage["projection_generation"] == 4
        assert lineage["claim_id"] == "claim-1"
        routed = RouterRequest(
            request_id=str(uuid4()),
            route="chat_completions",
            model=payload["model"],
            metadata=metadata,
            max_tokens=16,
            raw_body={
                "messages": payload["messages"],
                "max_tokens": 16,
                "temperature": 0,
                "stream": False,
                "chat_template_kwargs": {"enable_thinking": False},
            },
        )
        manager.assert_current_fresh()
        lease = await state.admission.acquire(candidate, routed.priority)
        try:
            try:
                await claim_fence.assert_executor_claim_current(routed, state)
            except claim_fence.ExecutorClaimFenceError:
                return JSONResponse({"detail": "claim_hold"}, status_code=403)
            adapter = OpenAICompatibleProvider(
                config, timeout_seconds=20, connect_timeout_seconds=2
            )
            if live_port is None:
                monkeypatch.setattr(
                    adapter,
                    "_client",
                    lambda: httpx.AsyncClient(
                        transport=httpx.MockTransport(provider_response),
                    ),
                )
            counts["provider_calls"] += 1
            reply = await adapter.chat_completions(routed, candidate.model.provider_model)
            return JSONResponse(reply.data)
        finally:
            await lease.release()

    async def gateway(scope, receive, send):
        # This is a synthetic authenticated principal, never a client header.
        if mode == "strict-owner":
            scope.setdefault("state", {})["verified_owner"] = {
                "authenticated": True,
                "owner_issuer": "synthetic",
                "owner_subject": "owner-1",
            }
        await ExecutorInferenceAuthMiddleware(app, state)(scope, receive, send)

    token = _token(
        signer,
        jti=str(uuid4()),
        allowed_model_aliases=[alias],
        projection_generation=3 if mode == "stale" else 4,
        owner_issuer="synthetic",
        owner_subject="owner-1",
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway),
        base_url="http://lab.test.invalid",
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "model": "local/wrong" if mode == "wrong-model" else alias,
                "messages": [{"role": "user", "content": "Return only the number 96."}],
                "max_tokens": 16,
            },
        )
    if mode == "accepted":
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["model"] == runtime_model
        assert payload["choices"][0]["message"]["content"].strip() == "96"
        assert payload["usage"]["completion_tokens"] > 0
        assert counts == {"claim_checks": 1, "provider_calls": 1}
    else:
        assert counts["provider_calls"] == 0
        assert (
            response.status_code
            == {"revoked": 403, "wrong-model": 401, "stale": 401, "strict-owner": 503}[mode]
        )
        if mode == "strict-owner":
            assert response.json()["detail"] == "shared_owner_attempt_authority_unverified"
        assert counts["claim_checks"] == (1 if mode == "revoked" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("port", "model"), [(19181, "lfm3-1.7b-x1-fast"), (8100, "bonsai2-27b-r9700")]
)
async def test_opt_in_native_completion_with_synthetic_claim(monkeypatch, port, model):
    if os.getenv("KIPNERTER_TEST_LOOPBACK_INFERENCE") != "1":
        pytest.skip("explicit opt-in to local synthetic inference required")
    await exercise(monkeypatch, "accepted", live_port=port, live_model=model)
