import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import httpx
import pytest

from auto_router.bound_attempt_broker import BoundAttemptClient, BoundReceipt, PreparedProviderRequest
from auto_router.bound_provider_gateway import (
    BoundProviderGateway, DispatchHold, DispatchIntent, ProviderTarget,
)

TARGET = ProviderTarget("https://model.invalid/v1/chat/completions", "runtime", "model.gguf", "a"*64,
                        "synthetic-provider-secret")
PREPARED = PreparedProviderRequest.prepare(runtime_id="runtime", provider_model="model.gguf",
    artifact_sha256="a"*64, route="chat_completions", payload={"messages": [{"role": "user", "content": "96"}],
    "max_tokens": 16, "stream": False})
INTENT = DispatchIntent("synthetic.executor.token", "r1", "local/model", 100, 16, PREPARED,
                        BoundReceipt("r1", 1, PREPARED.binding.digest, "reserved"))
RESPONSE = {"model": "model.gguf", "choices": [{"message": {"content": "96"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2}}


def fixture(*, revoke_at=None, broker_status=200, provider_status=200, result=RESPONSE,
            consumed_attempt=1, provider_error=False):
    events = []
    class Lease:
        count = 0
        async def assert_current(self, intent, target):
            assert target == TARGET and intent == INTENT
            self.count += 1
            events.append(f"check{self.count}")
            if self.count == revoke_at:
                raise RuntimeError("synthetic revoked")

    @asynccontextmanager
    async def authority(intent, target):
        events.append("acquire")
        try:
            yield Lease()
        finally:
            events.append("release")

    def broker(request):
        events.append("consume")
        return httpx.Response(broker_status, json={"request_id": "r1", "attempt": consumed_attempt,
            "binding_sha256": PREPARED.binding.digest, "status": "consumed", "dispatch_authorized": False})

    def provider(request):
        events.append("provider")
        assert request.content == PREPARED.body
        assert request.headers["authorization"] == "Bearer synthetic-provider-secret"
        assert INTENT.executor_token.encode() not in request.content
        if provider_error:
            raise httpx.ReadTimeout("synthetic lost response")
        return httpx.Response(provider_status, json=result,
                              headers={"Location": "https://other.invalid/"})

    consume = BoundAttemptClient(endpoint="https://broker.invalid/api/executor/attempts/v2/consume",
        role="consume", service_token="synthetic-consumption-secret-for-tests",
        transport=httpx.MockTransport(broker))
    gateway = BoundProviderGateway(target=TARGET, consume_client=consume, authority=authority,
                                   transport=httpx.MockTransport(provider))
    return gateway, events


def test_exact_bytes_and_authority_order():
    gateway, events = fixture()
    assert asyncio.run(gateway.execute(INTENT)) == RESPONSE
    assert events == ["acquire", "check1", "consume", "check2", "provider", "check3", "release"]


@pytest.mark.parametrize("at", [1, 2, 3])
def test_revocation_prevents_dispatch_or_terminal_publication(at):
    gateway, events = fixture(revoke_at=at)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(INTENT))
    assert events.count("provider") == int(at == 3)
    assert events.count("consume") == int(at >= 2)
    assert events[-1] == "release"


@pytest.mark.parametrize("status", [401, 409, 503])
def test_broker_failure_never_sends(status):
    gateway, events = fixture(broker_status=status)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(INTENT))
    assert "provider" not in events and events.count("consume") == 1


def test_consumption_attempt_mismatch_never_sends():
    gateway, events = fixture(consumed_attempt=2)
    with pytest.raises(DispatchHold, match="consumption_receipt_mismatch"):
        asyncio.run(gateway.execute(INTENT))
    assert "provider" not in events


@pytest.mark.parametrize("status", [302, 429, 503])
def test_provider_error_no_redirect_or_retry(status):
    gateway, events = fixture(provider_status=status)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(INTENT))
    assert events.count("provider") == 1


def test_lost_provider_response_no_retry():
    gateway, events = fixture(provider_error=True)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(INTENT))
    assert events.count("provider") == 1


@pytest.mark.parametrize("result", [RESPONSE | {"model": "other"}, RESPONSE | {"usage": {}},
    RESPONSE | {"usage": {"prompt_tokens": 101, "completion_tokens": 1}},
    RESPONSE | {"usage": {"prompt_tokens": 10, "completion_tokens": 17}}])
def test_unverified_provider_response_held(result):
    gateway, events = fixture(result=result)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(INTENT))
    assert events.count("provider") == 1


def test_wrong_reserved_binding_never_acquires_authority():
    gateway, events = fixture()
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(replace(INTENT, reservation=replace(INTENT.reservation,
            binding_sha256="b"*64))))
    assert events == []


@pytest.mark.parametrize("payload", [{"stream": True}, {"max_tokens": 17}, {"tools": []},
    {"max_completion_tokens": 16}])
def test_unsupported_payload_never_acquires_authority(payload):
    prepared = PreparedProviderRequest.prepare(runtime_id="runtime", provider_model="model.gguf",
        artifact_sha256="a"*64, route="chat_completions", payload={"max_tokens": 16, **payload})
    intent = replace(INTENT, prepared=prepared, reservation=replace(INTENT.reservation,
        binding_sha256=prepared.binding.digest))
    gateway, events = fixture()
    with pytest.raises(DispatchHold, match="unsupported_provider_request"):
        asyncio.run(gateway.execute(intent))
    assert events == []
