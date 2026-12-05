import asyncio
import base64
import json
from dataclasses import replace

import httpx
import pytest

from auto_router.tool_handoff_http_client import PATH, ToolHandoffHTTPClient, encode_envelope
from auto_router.tool_handoff_producer import HandoffHold, HandoffMaterial, canonical

URL = 'https://assistx.invalid' + PATH
SECRET = 'synthetic-handoff-service-credential'
TOKEN = 'synthetic-executor-token'
MATERIAL = HandoffMaterial(b'{}', b'{}', b'x'*64, b'{}', 'a'*64)
RECEIPT = dict(proposal_sha256='a'*64, status='recorded', execution_authorized=False)


def invoke(handler, **options):
    client = ToolHandoffHTTPClient(endpoint=URL, service_token=SECRET,
                                   transport=httpx.MockTransport(handler), **options)
    return asyncio.run(client(MATERIAL, TOKEN))


def test_canonical_wire_exact_bytes():
    def handler(request):
        assert str(request.url) == URL
        assert request.headers['authorization'] == 'Bearer ' + SECRET
        assert request.headers['accept-encoding'] == 'identity'
        assert request.headers['content-type'] == 'application/json'
        data = json.loads(request.content)
        assert request.content == canonical(data)
        assert data['executor_token'] == TOKEN
        for key, raw in [('proposal_b64', MATERIAL.proposal_json), ('handoff_b64', MATERIAL.handoff_json),
                         ('response_b64', MATERIAL.response_bytes), ('signature_b64', MATERIAL.signature)]:
            assert base64.b64decode(data[key], validate=True) == raw
        return httpx.Response(200, json=RECEIPT)
    assert invoke(handler) == RECEIPT


@pytest.mark.parametrize('status', [401, 403, 422, 429, 503, 307])
def test_error_or_redirect_no_retry(status):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(status, headers={'Location': 'https://other.invalid/'})
    with pytest.raises(HandoffHold):
        invoke(handler)
    assert len(calls) == 1


@pytest.mark.parametrize('change', [dict(proposal_sha256='b'*64), dict(status='pending'),
    dict(execution_authorized=True), dict(execution_authorized=0), dict(extra=1)])
def test_receipt_substitution(change):
    with pytest.raises(HandoffHold, match='handoff_http_receipt_invalid'):
        invoke(lambda _: httpx.Response(200, json=RECEIPT | change))


@pytest.mark.parametrize('raw', [b'x'*4097, b'{"status":"recorded","status":"recorded"}'])
def test_large_or_duplicate_receipt(raw):
    with pytest.raises(HandoffHold):
        invoke(lambda _: httpx.Response(200, content=raw, headers={'Content-Type':'application/json'}))


def test_encoded_receipt_denied():
    with pytest.raises(HandoffHold):
        invoke(lambda _: httpx.Response(200, json=RECEIPT, headers={'Content-Encoding':'gzip'}))


def test_lost_response_no_retry():
    calls = []
    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout('private diagnostic')
    with pytest.raises(HandoffHold, match='^handoff_http_outcome_unverified$'):
        invoke(handler)
    assert len(calls) == 1


@pytest.mark.parametrize('endpoint', ['http://assistx.invalid'+PATH, URL+'?x=1', URL+'#x',
    'https://user:secret@assistx.invalid'+PATH, 'https://assistx.invalid/other'])
def test_endpoint_configuration(endpoint):
    with pytest.raises(ValueError):
        ToolHandoffHTTPClient(endpoint=endpoint, service_token=SECRET)


@pytest.mark.parametrize('material,token', [(replace(MATERIAL, signature=b'x'), TOKEN),
    (replace(MATERIAL, response_bytes=b'x'*(2*1024*1024+1)), TOKEN), (MATERIAL, 'bad token')])
def test_bad_wire_material(material, token):
    with pytest.raises(HandoffHold):
        encode_envelope(material, token)
