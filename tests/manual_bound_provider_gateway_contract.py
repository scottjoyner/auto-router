import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest

from auto_router.bound_attempt_broker import BoundAttemptClient, PreparedProviderRequest
from auto_router.bound_provider_gateway import BoundProviderGateway, DispatchHold, DispatchIntent, ProviderTarget
from test_inference_bound_broker import setup, state, RESERVE, CONSUME
from test_inference_attempt_recovery import recoverable
from test_inference_attempt_witness import anchored
from test_inference_dispatch_fence import lab


@pytest.mark.parametrize('failure', [None, 'provider', 'witness'])
def test_actual_witnessed_broker_gateway(recoverable, failure):
    ledger, token, grant, binding, witness, _ = recoverable
    app, _, _ = setup(recoverable)
    prepared = PreparedProviderRequest.prepare(runtime_id=binding.runtime_id,
        provider_model=binding.provider_model, artifact_sha256=binding.artifact_sha256,
        route=binding.route, payload={'messages':[{'role':'user','content':'96'}], 'max_tokens':10})
    body = dict(executor_token=token, request_id='gateway-contract', model='local/model',
                input_tokens=10, output_tokens=10, prepared=prepared)
    def client(role, secret):
        return BoundAttemptClient(endpoint='https://broker.invalid/api/executor/attempts/v2/'+role,
            role=role, service_token=secret, transport=httpx.ASGITransport(app=app.app))
    provider_calls=[]
    target=ProviderTarget('https://provider.invalid/v1/chat/completions',binding.runtime_id,
                          binding.provider_model,binding.artifact_sha256)
    class Lease:
        async def assert_current(self,intent,target):
            assert intent.prepared == prepared
    @asynccontextmanager
    async def authority(intent,target):
        yield Lease()
    def provider(request):
        provider_calls.append(request.content)
        assert request.content == prepared.body
        assert 'authorization' not in request.headers
        if failure == 'provider':
            raise httpx.ReadTimeout('synthetic lost provider response')
        return httpx.Response(200,json={'model':binding.provider_model,'choices':[{'message':{'content':'96'}}],
                 'usage':{'prompt_tokens':5,'completion_tokens':1}})
    async def run():
        receipt=await client('reserve',RESERVE).submit(**body)
        intent=DispatchIntent(**body,reservation=receipt)
        def gateway():
            return BoundProviderGateway(target=target,consume_client=client('consume',CONSUME),authority=authority,
                transport=httpx.MockTransport(provider))
        if failure == 'witness':
            witness.mode='lost'
        if failure:
            with pytest.raises(DispatchHold):
                await gateway().execute(intent)
        else:
            assert (await gateway().execute(intent))['choices'][0]['message']['content']=='96'
        witness.mode=None
        with pytest.raises(DispatchHold):
            await gateway().execute(intent)
    asyncio.run(run())
    assert len(provider_calls)==(0 if failure=='witness' else 1)
    assert state(recoverable)==((1,0,2) if failure=='witness' else (1,1,2))
