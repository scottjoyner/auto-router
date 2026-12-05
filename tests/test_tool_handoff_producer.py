import json
import time
from copy import deepcopy

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from auto_router.tool_handoff_producer import HandoffHold, build_handoff, canonical, digest


@pytest.fixture
def lab():
    signer = Ed25519PrivateKey.generate()
    claims = dict(task_id='task', claim_id='claim', agent_id='agent', owner_issuer='issuer',
                  owner_subject='owner', projection_generation=4, allowed_tools=['read_trace'],
                  scopes=['inference'], exp=int(time.time())+120)
    tool = {'type':'function','function':{'name':'read_trace','parameters':{'type':'object'}}}
    response = {'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','tool_calls':[
        {'id':'call1','type':'function','function':{'name':'read_trace','arguments':'{ "limit": 2 }'}}]}}]}
    return dict(authority_id='lab', producer_id='gateway', signer=signer, request_id='r1',
                binding_sha256='a'*64, executor_token='synthetic-token', payload={'tools':[tool]},
                response=response, verify_executor=lambda _: claims,
                validate_proposal=lambda p,r: None), claims


def test_signature_and_canonical_contract(lab):
    opts, _ = lab
    material = build_handoff(**opts)
    p, h = json.loads(material.proposal_json), json.loads(material.handoff_json)
    assert p['arguments_json'] == '{"limit":2}'
    assert p['response_sha256'] == digest(material.response_bytes)
    assert p['schema_sha256'] == digest(canonical(opts['payload']['tools'][0]))
    expected = digest(canonical(['assistx-tool-proposal-v1','r1','task','claim','issuer','owner',4,
        'a'*64,p['response_sha256'],'call1','read_trace',digest(b'{"limit":2}'),p['schema_sha256']]))
    assert material.proposal_sha256 == h['proposal_sha256'] == expected
    signed = canonical(['assistx-tool-handoff-v1','lab','gateway',expected,digest(b'synthetic-token'),
                        h['issued_at_ms'],h['expires_at_ms']])
    opts['signer'].public_key().verify(material.signature,signed)
    assert material.execution_authorized is False
    assert 'synthetic-token' not in repr(material)


@pytest.mark.parametrize('change',[{'allowed_tools':[]},{'owner_subject':'bad owner'},
    {'projection_generation':True},{'agent_id':None},{'exp':1},{'scopes':[]}])
def test_invalid_claim(lab,change):
    opts, claims = lab
    claims.update(change)
    with pytest.raises(HandoffHold):
        build_handoff(**opts)


@pytest.mark.parametrize('raw',['{"limit":2,"limit":3}','[]','{"x":NaN}','{"x":1e999}'])
def test_invalid_arguments(lab,raw):
    opts,_ = lab
    opts['response']['choices'][0]['message']['tool_calls'][0]['function']['arguments']=raw
    with pytest.raises(HandoffHold):
        build_handoff(**opts)


def test_mutating_validator_denied(lab):
    opts,_=lab
    def mutate(p,r):
        r['extra']=True
    opts['validate_proposal']=mutate
    with pytest.raises(HandoffHold,match='validator_mutated_material'):
        build_handoff(**opts)


def test_validator_failure_redacted(lab):
    opts,_=lab
    def deny(*_):
        raise RuntimeError('private diagnostic')
    opts['validate_proposal']=deny
    with pytest.raises(HandoffHold,match='^handoff_material_not_verified$'):
        build_handoff(**opts)


def test_expiry_is_capped_by_verified_token(lab):
    opts,claims=lab
    claims['exp']=int(time.time())+5
    h=json.loads(build_handoff(**opts).handoff_json)
    assert h['expires_at_ms']==claims['exp']*1000


def test_ambiguous_definition_denied(lab):
    opts,_=lab
    opts['payload']['tools'].append(deepcopy(opts['payload']['tools'][0]))
    with pytest.raises(HandoffHold,match='tool_definition_missing_or_ambiguous'):
        build_handoff(**opts)
