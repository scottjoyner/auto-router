import asyncio
import hashlib
import json
from dataclasses import replace

import httpx
import pytest

from auto_router.attempt_broker import ReservationDenied, ReservationHold
from auto_router.bound_attempt_broker import BoundAttemptClient, PreparedProviderRequest

BASE = "https://broker.invalid/api/executor/attempts/v2/"
SECRET = "synthetic-reservation-secret-for-tests"
PREPARED = PreparedProviderRequest.prepare(runtime_id="node-1", provider_model="model.gguf",
    artifact_sha256="a"*64, route="chat_completions", payload={"messages": [{"content": "test"}]})
REQUEST = dict(executor_token="synthetic.token", request_id="r1", model="local/model",
               input_tokens=10, output_tokens=16, prepared=PREPARED)


def invoke(handler, role="reserve", **kwargs):
    client = BoundAttemptClient(endpoint=BASE+role, role=role, service_token=SECRET,
                                transport=httpx.MockTransport(handler), **kwargs)
    return asyncio.run(client.submit(**REQUEST))


def receipt(role="reserve"):
    return dict(request_id="r1", attempt=1, binding_sha256=PREPARED.binding.digest,
                status="reserved" if role == "reserve" else "consumed", dispatch_authorized=False)


@pytest.mark.parametrize("role", ["reserve", "consume"])
def test_exact_role_and_binding(role):
    def handler(request):
        assert str(request.url) == BASE+role
        assert request.headers["Authorization"] == "Bearer " + SECRET
        body = json.loads(request.content)
        assert body["dispatch"]["payload_sha256"] == hashlib.sha256(PREPARED.body).hexdigest()
        assert body["dispatch"]["provider_model"] == "model.gguf"
        assert "messages" not in body
        return httpx.Response(200, json=receipt(role))
    result = invoke(handler, role)
    assert result.dispatch_authorized is False and result.binding_sha256 == PREPARED.binding.digest


def test_prepared_bytes_cannot_be_changed():
    with pytest.raises(ValueError, match="provider_payload_binding_mismatch"):
        replace(PREPARED, body=PREPARED.body+b" ")
    with pytest.raises(ValueError, match="provider_model_binding_mismatch"):
        replace(PREPARED, binding=replace(PREPARED.binding, provider_model="other"))


@pytest.mark.parametrize("update", [dict(status="consumed"), dict(binding_sha256="b"*64),
    dict(dispatch_authorized=True), dict(attempt=True), dict(request_id="other"), dict(extra=1)])
def test_receipt_substitution_holds(update):
    with pytest.raises(ReservationHold):
        invoke(lambda _: httpx.Response(200, json=receipt()|update))


@pytest.mark.parametrize("status", [409, 401, 503, 307, 429])
def test_no_retry(status):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(status, headers={"Location": "https://other.invalid/"})
    with pytest.raises(ReservationDenied if status in (409, 401) else ReservationHold):
        invoke(handler)
    assert len(calls) == 1


def test_wrong_role_endpoint_denied():
    with pytest.raises(ValueError):
        BoundAttemptClient(endpoint=BASE+"consume", role="reserve", service_token=SECRET)


def test_lost_response_is_hold():
    calls = []
    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("private diagnostic")
    with pytest.raises(ReservationHold, match="^bound_attempt_outcome_unknown$"):
        invoke(handler)
    assert len(calls) == 1
