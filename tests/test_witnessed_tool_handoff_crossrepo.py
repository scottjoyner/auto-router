"""Opt-in, pinned AssistX #732 integration; no real model or tool effects."""
import asyncio
import hashlib
import json
import os
import sqlite3
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI

from auto_router.bound_attempt_broker import BoundAttemptClient, PreparedProviderRequest
from auto_router.bound_provider_gateway import BoundProviderGateway, DispatchHold, DispatchIntent, ProviderTarget
from auto_router.bound_tool_proposals import ToolProposalPolicy
from auto_router.tool_handoff_http_client import PATH, ToolHandoffHTTPClient
from auto_router.tool_handoff_producer import HandoffHold, canonical, digest
from auto_router.tool_handoff_publication import SignedToolPublisher

SOURCE = os.getenv('ASSISTX_WITNESSED_SOURCE_DIR')
pytestmark = pytest.mark.skipif(not SOURCE, reason='explicit pinned AssistX source required')
PINNED = {
    'executor_security': '46e3374f5b4cec8003acd6db1859252a13d353cd',
    'owner_identity': '392fa5780d5ddd450f798281b711b99512b2e692',
    'inference_attempt_ledger': 'a62f201c260ee4a8fef174b134444b365e5af4a2',
    'inference_attempt_witness': 'ed694dfbb6e5d5066a873d3636c1fb77caf7da8d',
    'tool_proposal_custody': 'a127774f97c9748504a81d7f1bd3ca0b140b5fb4',
    'tool_proposal_handoff': '1930dc4021a8b309d7cbeaaa3a665421b7260008',
    'tool_handoff_http': '76f2530b36278d12b12262d66223ab2de54375ee',
    'tool_consumed_evidence': '2e452b4915f63fec05d435abe18c3d4c4fab7e54',
}


@pytest.fixture
def components(tmp_path, monkeypatch):
    import types
    package = 'assistx_witnessed_fixture'
    module = types.ModuleType(package)
    module.__path__ = []
    monkeypatch.setitem(sys.modules, package, module)
    loaded = {}
    for name in ('owner_identity', 'executor_security', 'inference_attempt_ledger',
                 'inference_attempt_witness', 'tool_proposal_custody', 'tool_proposal_handoff',
                 'tool_handoff_http', 'tool_consumed_evidence'):
        raw = (Path(SOURCE) / (name + '.py')).read_bytes()
        if name == 'executor_security':
            raw = b''.join(raw.splitlines(keepends=True)[:193])  # Exact codec only.
        blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
        assert blob == PINNED[name]
        qualified = package + '.' + name
        child = types.ModuleType(qualified)
        child.__package__ = package
        monkeypatch.setitem(sys.modules, qualified, child)
        exec(compile(raw, qualified, 'exec'), child.__dict__)
        loaded[name] = child
    return loaded


@pytest.mark.parametrize('mode,rows,calls', [('normal', 1, 1), ('unconsumed', 0, 1),
    ('witness_offline', 0, 1), ('revoked_after_record', 1, 1), ('lost_receipt', 1, 1)])
def test_gateway_to_witnessed_custody(tmp_path, components, mode, rows, calls):
    c = components
    lm, wm = c['inference_attempt_ledger'], c['inference_attempt_witness']
    cm, em, hm = c['tool_proposal_custody'], c['tool_consumed_evidence'], c['tool_handoff_http']
    tmp_path.chmod(0o700)
    db = tmp_path / 'attempts.db'
    with sqlite3.connect(db) as conn:
        conn.executescript(lm.SCHEMA)
        conn.execute("INSERT INTO authority VALUES(1,'lab',0)")
    db.chmod(0o600)
    codec = c['executor_security'].ExecutorTokenCodec
    signer = codec(private_key=Ed25519PrivateKey.generate(), key_id='lab')
    verifier = codec(public_key=signer.public_key, key_id='lab')
    now = int(time.time())
    claims = dict(iss='assistx', aud=['auto-router'], iat=now, exp=now+120, jti='first',
        task_id='task', claim_id='claim', agent_id='agent', owner_issuer='issuer', owner_subject='owner',
        projection_generation=4, scopes=['inference'], allowed_tools=['read_trace'],
        allowed_model_aliases=['local/model'], max_input_tokens=100, max_output_tokens=20, max_attempts=2)
    token = signer.encode(claims)
    grant = lm.ClaimGrant('task','claim','agent','issuer','owner',4,(now+300)*1000,3)
    lm.DurableAttemptLedger(db,'lab',verifier).provision(grant)

    class Witness:
        key = Ed25519PrivateKey.generate()
        generation = 0
        offline = False

        def read(self, authority, nonce):
            if self.offline:
                raise OSError('synthetic offline')
            statement = wm.WitnessStatement(authority,self.generation,self.root,nonce,b'')
            return replace(statement,signature=self.key.sign(statement.message()))

        def advance(self, authority, generation, root, successor, nonce):
            assert (generation,root) == (self.generation,self.root)
            self.generation += 1
            self.root = successor
            return self.read(authority,nonce)

    witness = Witness()
    with sqlite3.connect(db) as conn:
        witness.root = wm.state_root(conn)
    ledger = wm.WitnessedAttemptLedger(db,'lab',verifier,witness=witness,witness_key=witness.key.public_key())
    tool = {'type':'function','function':{'name':'read_trace','parameters':{'type':'object',
        'properties':{'limit':{'type':'integer'}},'required':['limit'],'additionalProperties':False}}}
    prepared = PreparedProviderRequest.prepare(runtime_id='runtime',provider_model='model.gguf',
        artifact_sha256='a'*64,route='chat_completions',payload={'messages':[{'role':'user','content':'test'}],
        'tools':[tool],'max_tokens':10,'stream':False})
    reply = {'model':'model.gguf','choices':[{'finish_reason':'tool_calls','message':{'role':'assistant',
        'tool_calls':[{'id':'call1','type':'function','function':{'name':'read_trace','arguments':'{"limit":2}'}}]}}],
        'usage':{'prompt_tokens':10,'completion_tokens':5}}
    provider_calls, publications = [], []

    # HTTP broker adapter uses the actual ledger, but is not the production V2 broker.
    def broker(request):
        body = json.loads(request.content)
        binding = lm.DispatchBinding(**body.pop('dispatch'))
        executor = body.pop('executor_token')
        assert executor == token and binding.digest == prepared.binding.digest
        reserve = request.url.path.endswith('/reserve')
        try:
            attempt = (ledger.reserve if reserve else ledger.consume_dispatch)(executor,dispatch=binding,**body) \
                if reserve or mode != 'unconsumed' else 1
        except Exception:
            return httpx.Response(503)
        return httpx.Response(200,json=dict(request_id=body['request_id'],attempt=attempt,
            binding_sha256=binding.digest,status='reserved' if reserve else 'consumed',dispatch_authorized=False))

    def client(role):
        return BoundAttemptClient(endpoint='https://broker.invalid/api/executor/attempts/v2/'+role,
            role=role,service_token='synthetic-role-secret-for-testing-'+role,transport=httpx.MockTransport(broker))

    custody_path = tmp_path/'custody.db'
    with sqlite3.connect(custody_path) as conn:
        conn.executescript(cm.SCHEMA)
        conn.execute("INSERT INTO custody VALUES(1,'custody',0)")
    custody_path.chmod(0o600)
    producer, reviewer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    custody = cm.ToolProposalCustody(custody_path,'custody',reviewer.public_key())
    reads = 0

    def read(_):
        nonlocal reads
        reads += 1
        if mode == 'revoked_after_record' and reads == 2:
            ledger.revoke(grant)
        return dict(claims,active=True,lease_expires_at_ts=claims['exp']*1000,
                    projection_expires_at_ts=claims['exp']*1000)

    receiver = em.build_witnessed_tool_handoff(custody,ledger=ledger,producer_id='gateway',
        producer_key=producer.public_key(),approved_schema_digests={'read_trace':digest(canonical(tool))},read_claim=read)
    secret = 'synthetic-handoff-service-credential'
    app = FastAPI()
    app.include_router(hm.build_tool_handoff_router(receiver,service_token=secret))

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self,request):
            async with httpx.ASGITransport(app=app) as transport:
                result = await transport.handle_async_request(request)
                if mode == 'lost_receipt':
                    await result.aclose()
                    raise httpx.ReadTimeout('synthetic lost receipt')
                return result

    http = ToolHandoffHTTPClient(endpoint='https://assistx.invalid'+PATH,service_token=secret,transport=Transport())

    async def sink(material,executor):
        publications.append((material,executor))
        return await http(material,executor)

    def provider(request):
        provider_calls.append(request.content)
        assert request.content == prepared.body
        if mode == 'witness_offline':
            witness.offline = True
        return httpx.Response(200,json=reply)

    class Lease:
        async def assert_current(self,*_):
            pass  # Physical runtime authority is intentionally synthetic.
        async def assert_tool_scope(self, intent, target, names):
            assert names == ('read_trace',)

    @asynccontextmanager
    async def authority(*_):
        yield Lease()

    async def run():
        request = dict(executor_token=token,request_id='r1',model='local/model',input_tokens=100,
                       output_tokens=10,prepared=prepared)
        receipt = await client('reserve').submit(**request)
        gateway = BoundProviderGateway(target=ProviderTarget('https://model.invalid/v1/chat/completions',
            'runtime','model.gguf','a'*64),consume_client=client('consume'),authority=authority,
            transport=httpx.MockTransport(provider),tool_policy=ToolProposalPolicy.from_definitions([tool]),
            tool_publisher=SignedToolPublisher(authority_id='custody',producer_id='gateway',signer=producer,
                verify_executor=lambda t:verifier.decode(t,audience='auto-router'),sink=sink))
        intent = DispatchIntent(**request,reservation=receipt)
        if mode == 'normal':
            assert await gateway.execute(intent) == reply
        else:
            with pytest.raises(DispatchHold):
                await gateway.execute(intent)
        witness.offline = False
        # Replay the exact handoff, not the provider request.
        if rows:
            with pytest.raises(HandoffHold, match="handoff_http_outcome_unverified"):
                await http(*publications[0])

    asyncio.run(run())
    assert len(provider_calls) == calls and len(publications) == 1
    with sqlite3.connect(custody_path) as conn:
        stored = conn.execute('SELECT proposal_digest,review_key FROM proposals').fetchall()
    assert stored == ([(publications[0][0].proposal_sha256,None)] if rows else [])
    assert witness.generation == {'unconsumed':1,'revoked_after_record':3}.get(mode,2)
