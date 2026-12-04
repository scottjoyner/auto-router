import asyncio

import httpx
import pytest

from auto_router.attempt_broker import AttemptBrokerClient, AttemptBrokerHold

SERVICE = "synthetic-service-credential-for-broker-tests"
TOKEN = "synthetic-executor-token"
REQUEST = dict(request_id="r1", model="local/model", input_tokens=10, output_tokens=10)


def receipt(**overrides):
    return (
        dict(request_id="r1", attempt=1, status="reserved", dispatch_authorized=False) | overrides
    )


def client(handler, **kwargs):
    return AttemptBrokerClient(
        "https://broker.test.invalid",
        SERVICE,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


@pytest.mark.asyncio
async def test_receipt_is_not_dispatch_authority():
    calls = []

    async def handler(request):
        import json

        calls.append(request)
        assert request.headers["Authorization"] == "Bearer " + SERVICE
        assert str(request.url) == "https://broker.test.invalid/api/executor/attempts/reserve"
        assert json.loads(request.content) == {"executor_token": TOKEN, **REQUEST}
        return httpx.Response(200, json=receipt())

    result = await client(handler).reserve(TOKEN, **REQUEST)
    assert result.attempt == 1
    assert result.dispatch_authorized is False
    assert len(calls) == 1


@pytest.mark.parametrize("status", [302, 401, 403, 409, 422, 429, 500, 503])
@pytest.mark.asyncio
async def test_rejection_or_redirect_never_retries(status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            status, headers={"Location": "https://other.test.invalid"}, text=TOKEN
        )

    with pytest.raises(AttemptBrokerHold, match="reservation_not_confirmed") as error:
        await client(handler).reserve(TOKEN, **REQUEST)
    assert TOKEN not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "payload",
    [
        receipt(request_id="other"),
        receipt(attempt=True),
        receipt(attempt=0),
        receipt(dispatch_authorized=True),
        receipt(dispatch_authorized="false"),
        receipt(status="retry"),
        receipt(extra="unexpected"),
        [],
    ],
)
@pytest.mark.asyncio
async def test_invalid_receipt_is_not_accepted(payload):
    with pytest.raises(AttemptBrokerHold, match="reservation_receipt_invalid"):
        await client(lambda _: httpx.Response(200, json=payload)).reserve(TOKEN, **REQUEST)


@pytest.mark.asyncio
async def test_ambiguous_network_failure_not_retried():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadError("private diagnostic " + TOKEN, request=request)

    with pytest.raises(AttemptBrokerHold, match="reservation_outcome_unconfirmed") as error:
        await client(handler).reserve(TOKEN, **REQUEST)
    assert TOKEN not in str(error.value)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_absolute_deadline_holds():
    calls = []

    async def handler(request):
        calls.append(request)
        await asyncio.sleep(1)
        return httpx.Response(200, json=receipt())

    with pytest.raises(AttemptBrokerHold, match="reservation_outcome_unconfirmed"):
        await client(handler, timeout_seconds=0.01).reserve(TOKEN, **REQUEST)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_oversized_or_invalid_response_holds():
    for data in (b"x" * 4097, b"not json"):
        with pytest.raises(AttemptBrokerHold):
            await client(lambda _, data=data: httpx.Response(200, content=data)).reserve(
                TOKEN, **REQUEST
            )


@pytest.mark.parametrize(
    "url",
    [
        "http://broker.test.invalid",
        "http://127.0.0.1:1234",
        "https://user:pass@host",
        "https://host/path",
        "https://host?token=secret",
        "https://host/#fragment",
    ],
)
def test_unsafe_origin_rejected(url):
    with pytest.raises(ValueError):
        AttemptBrokerClient(url, SERVICE)


def test_loopback_http_requires_explicit_opt_in():
    AttemptBrokerClient("http://127.0.0.1:1234", SERVICE, allow_loopback_http=True)
    with pytest.raises(ValueError):
        AttemptBrokerClient("http://example.invalid", SERVICE, allow_loopback_http=True)


@pytest.mark.parametrize(
    "overrides",
    [
        {"input_tokens": True},
        {"output_tokens": 0},
        {"request_id": ""},
        {"model": "a b"},
    ],
)
@pytest.mark.asyncio
async def test_invalid_input_never_contacts_broker(overrides):
    def handler(_):
        pytest.fail("unexpected broker request")

    with pytest.raises(ValueError):
        await client(handler).reserve(TOKEN, **(REQUEST | overrides))
