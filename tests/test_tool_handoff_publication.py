import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from auto_router.tool_handoff_producer import HandoffHold, canonical, digest
from auto_router.tool_handoff_publication import SignedToolPublisher


@pytest.fixture
def lab():
    key = Ed25519PrivateKey.generate()
    claims = dict(task_id='task', claim_id='claim', owner_issuer='issuer', owner_subject='owner',
                  agent_id='agent', projection_generation=4, exp=int(time.time())+120,
                  scopes=['inference'], allowed_tools=['read_trace'])
    tool = {'type':'function','function':{'name':'read_trace','parameters':{'type':'object'}}}
    response = {'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','tool_calls':[
        {'id':'call1','type':'function','function':{'name':'read_trace','arguments':'{"limit":2}'}}]}}]}
    intent = SimpleNamespace(request_id='r1', executor_token='synthetic-token',
        prepared=SimpleNamespace(body=canonical({'tools':[tool]}), binding=SimpleNamespace(digest='a'*64)))
    calls = []

    class Policy:
        def requested(self, p):
            assert p['tools'] == [tool]
            return ('read_trace',)
        def validate_response(self, p, r, names):
            assert names == ('read_trace',)
            assert r['choices'][0]['message']['tool_calls'][0]['function']['name'] == 'read_trace'

    def publisher(change=None, *, error=None, mutate=False, delay=0, timeout=3):
        async def sink(material, token):
            calls.append(material)
            assert token == 'synthetic-token'
            h = json.loads(material.handoff_json)
            key.public_key().verify(material.signature, canonical(['assistx-tool-handoff-v1',
                'lab', 'gateway', material.proposal_sha256, digest(token.encode()),
                h['issued_at_ms'], h['expires_at_ms']]))
            assert json.loads(material.proposal_json)['binding_sha256'] == 'a'*64
            if delay:
                await asyncio.sleep(delay)
            if error:
                raise error
            if mutate:
                response['other'] = 'changed'
            return dict(proposal_sha256=material.proposal_sha256, status='recorded',
                        execution_authorized=False) | (change or {})
        return SignedToolPublisher(authority_id='lab', producer_id='gateway', signer=key,
            verify_executor=lambda _: claims, sink=sink, timeout_seconds=timeout)
    return SimpleNamespace(publisher=publisher, intent=intent, response=response,
                           policy=Policy(), claims=claims, calls=calls)


def test_publish_exact_signed_material(lab):
    result = asyncio.run(lab.publisher().publish(lab.intent, lab.response, lab.policy))
    assert len(lab.calls) == 1 and result == lab.calls[0].proposal_sha256
    assert lab.calls[0].response_bytes == canonical(lab.response)


@pytest.mark.parametrize('change', [{'proposal_sha256':'b'*64}, {'status':'pending'},
    {'execution_authorized':True}, {'execution_authorized':0}, {'extra':1}])
def test_bad_receipt_holds_without_retry(lab, change):
    with pytest.raises(HandoffHold, match='tool_publication_receipt_invalid'):
        asyncio.run(lab.publisher(change).publish(lab.intent, lab.response, lab.policy))
    assert len(lab.calls) == 1


def test_sink_failure_redacted_and_no_retry(lab):
    with pytest.raises(HandoffHold, match='^tool_publication_unverified$'):
        asyncio.run(lab.publisher(error=OSError('private')).publish(lab.intent, lab.response, lab.policy))
    assert len(lab.calls) == 1


def test_sink_timeout_holds_without_retry(lab):
    with pytest.raises(HandoffHold, match='^tool_publication_unverified$'):
        asyncio.run(lab.publisher(delay=.1, timeout=.001).publish(lab.intent, lab.response, lab.policy))
    assert len(lab.calls) == 1


def test_response_mutation_held(lab):
    with pytest.raises(HandoffHold, match='tool_publication_receipt_invalid'):
        asyncio.run(lab.publisher(mutate=True).publish(lab.intent, lab.response, lab.policy))
    assert len(lab.calls) == 1


def test_invalid_claim_never_publishes(lab):
    lab.claims['allowed_tools'] = []
    with pytest.raises(HandoffHold):
        asyncio.run(lab.publisher().publish(lab.intent, lab.response, lab.policy))
    assert lab.calls == []


def test_policy_failure_never_publishes(lab):
    lab.response['choices'][0]['message']['tool_calls'][0]['function']['name'] = 'other'
    with pytest.raises(HandoffHold):
        asyncio.run(lab.publisher().publish(lab.intent, lab.response, lab.policy))
    assert lab.calls == []
