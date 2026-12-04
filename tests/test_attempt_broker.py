from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from auto_router.attempt_broker import AttemptBrokerClient, ReservationDenied, ReservationHold

ENDPOINT = "https://broker.invalid/api/executor/attempts/reserve"
SERVICE = "synthetic-broker-service-token-only"
REQUEST = dict(executor_token="synthetic.executor.token", request_id="request-1",
               model="local/model", input_tokens=100, output_tokens=16)
RECEIPT = dict(request_id="request-1", attempt=1, status="reserved", dispatch_authorized=False)


def invoke(handler, **kwargs):
    client = AttemptBrokerClient(endpoint=ENDPOINT, service_token=SERVICE,
                                 transport=httpx.MockTransport(handler), **kwargs)
    return asyncio.run(client.reserve(**REQUEST))


def test_exact_receipt_is_not_dispatch_authority():
    def handler(request):
        assert str(request.url) == ENDPOINT
        assert request.headers["Authorization"] == "Bearer " + SERVICE
        assert json.loads(request.content) == REQUEST
        return httpx.Response(200, json=RECEIPT)

    result = invoke(handler)
    assert result.request_id == "request-1"
    assert result.attempt == 1
    assert result.dispatch_authorized is False


@pytest.mark.parametrize("status", [401, 403, 409, 422])
def test_refusal_is_not_retried(status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, text="private diagnostic")

    with pytest.raises(ReservationDenied, match="^attempt_reservation_refused$"):
        invoke(handler)
    assert len(calls) == 1


@pytest.mark.parametrize("status", [201, 204, 302, 307, 429, 500, 503])
def test_ambiguous_status_and_redirect_never_retry(status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, headers={"Location": "https://untrusted.invalid/"})

    with pytest.raises(ReservationHold, match="^attempt_reservation_outcome_unknown$"):
        invoke(handler)
    assert len(calls) == 1


@pytest.mark.parametrize("update", [
    {"dispatch_authorized": True}, {"dispatch_authorized": 0}, {"attempt": True},
    {"attempt": 0}, {"attempt": 100001}, {"request_id": "other"},
    {"status": "authorized"}, {"extra": "unexpected"},
])
def test_invalid_receipt_is_held(update):
    with pytest.raises(ReservationHold, match="^invalid_attempt_reservation_receipt$"):
        invoke(lambda _: httpx.Response(200, json={**RECEIPT, **update}))


@pytest.mark.parametrize("body", [b"not json", b"x" * 4097, b"{}", b"[]"])
def test_invalid_or_oversized_response_is_held(body):
    with pytest.raises(ReservationHold, match="^invalid_attempt_reservation_receipt$"):
        invoke(lambda _: httpx.Response(200, content=body))


def test_transport_failure_is_redacted_and_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("private credential in diagnostic")

    with pytest.raises(ReservationHold, match="^attempt_reservation_outcome_unknown$"):
        invoke(handler)
    assert len(calls) == 1


def test_total_deadline_is_bounded():
    async def handler(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json=RECEIPT)

    with pytest.raises(ReservationHold, match="^attempt_reservation_outcome_unknown$"):
        invoke(handler, timeout_seconds=0.01)


@pytest.mark.parametrize("endpoint", [
    "http://broker.invalid/api/executor/attempts/reserve",
    "https://user:pass@broker.invalid/api/executor/attempts/reserve",
    ENDPOINT + "?token=secret", ENDPOINT + "#x", "https://broker.invalid/other",
])
def test_endpoint_must_be_explicit_https(endpoint):
    with pytest.raises(ValueError, match="invalid_attempt_broker_endpoint"):
        AttemptBrokerClient(endpoint=endpoint, service_token=SERVICE)


def test_bad_request_is_rejected_before_network():
    def handler(request):
        pytest.fail("must not dispatch")

    client = AttemptBrokerClient(endpoint=ENDPOINT, service_token=SERVICE,
                                 transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="invalid_attempt_reservation_request"):
        asyncio.run(client.reserve(**{**REQUEST, "input_tokens": True}))


def test_duplicate_receipt_keys_are_rejected():
    body = b'{"request_id":"request-1","attempt":2,"attempt":1,"status":"reserved","dispatch_authorized":false}'
    with pytest.raises(ReservationHold, match="^invalid_attempt_reservation_receipt$"):
        invoke(lambda _: httpx.Response(200, content=body))


def test_compressed_receipt_is_rejected():
    import gzip

    with pytest.raises(ReservationHold, match="^invalid_attempt_reservation_receipt$"):
        invoke(lambda _: httpx.Response(200, content=gzip.compress(json.dumps(RECEIPT).encode()),
                                        headers={"Content-Encoding": "gzip"}))
