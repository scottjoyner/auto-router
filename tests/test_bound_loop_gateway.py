import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest

from auto_router.bound_attempt_broker import BoundAttemptClient, BoundReceipt, PhysicalBinding
from auto_router.bound_loop_gateway import BoundLoopGateway, LoopTarget, OwnerTerminal, LoopGatewayHold


CID="agentloop:"+"a"*64
TARGET=LoopTarget("handle","alias","runtime","provider-model","b"*64,4096)
PAYLOAD={"model":"provider-model","messages":[{"role":"system","content":"instruction"},
          {"role":"user","content":"private prompt"}],"max_tokens":1024,"stream":False,"temperature":0.1}


def fixture(*,bad_binding=False,wrong_model=False,verified=True,revoked=False,bad_consumed=False):
    calls=[]
    def authority(*_):
        return not revoked or not calls
    def reserve(request):
        body=json.loads(request.content)
        calls.append(("reserve",body))
        assert request.url.path == "/api/executor/attempts/v2/reserve"
        binding=PhysicalBinding(**body["dispatch"])
        return httpx.Response(200,json={"request_id":body["request_id"],"attempt":1,
             "binding_sha256":"c"*64 if bad_binding else binding.digest,"status":"reserved","dispatch_authorized":False})
    client=BoundAttemptClient(endpoint="https://authority.example/api/executor/attempts/v2/reserve",
              role="reserve",service_token="x"*32,transport=httpx.MockTransport(reserve))
    async def owner(token,target,prepared,reserved,deadline):
        calls.append(("owner",prepared.body))
        assert hashlib.sha256(prepared.body).hexdigest()==calls[0][1]["dispatch"]["payload_sha256"]
        receipt=BoundReceipt(reserved.request_id,reserved.attempt+int(bad_consumed),
                             reserved.binding_sha256,"consumed")
        response={"model":"wrong" if wrong_model else target.provider_model,
                  "choices":[{"finish_reason":"stop","message":{"role":"assistant","content":'{\"answer\":\"done\"}'}}],
                  "usage":{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30}}
        return OwnerTerminal(receipt,json.dumps(response).encode(),{"owner_attestation":"fixture"})
    gateway=BoundLoopGateway(target=TARGET,reservation_client=client,authorize=authority,
           count_tokens=lambda *_:20,owner_dispatch=owner,verify_terminal=lambda *_:verified)
    return gateway,calls


async def execute(gateway,round_index=1):
    return await gateway.execute(executor_token="token",model_handle="handle",router_alias="alias",
         payload=PAYLOAD,timeout_seconds=5,correlation_id=CID,round_index=round_index)


@pytest.mark.asyncio
async def test_reserve_exact_bytes_then_owner_dispatch():
    gateway,calls=fixture()
    result=await execute(gateway)
    assert result["model"]=="provider-model"
    assert [c[0] for c in calls]==["reserve","owner"]
    assert calls[0][1]["input_tokens"]==20
    assert calls[0][1]["model"]=="alias"
    assert calls[0][1]["request_id"]=="loop:"+hashlib.sha256(f"{CID}:1".encode()).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs,expected_calls",[
    ({"bad_binding":True},1),({"revoked":True},1),
    ({"wrong_model":True},2),({"verified":False},2),({"bad_consumed":True},2)])
async def test_ambiguous_or_inconsistent_execution_never_retries(kwargs,expected_calls):
    gateway,calls=fixture(**kwargs)
    with pytest.raises(LoopGatewayHold):
        await execute(gateway)
    assert len(calls)==expected_calls


@pytest.mark.asyncio
async def test_context_budget_prevents_reservation():
    gateway,calls=fixture()
    gateway.count_tokens=lambda *_:4096
    with pytest.raises(LoopGatewayHold):
        await execute(gateway)
    assert not calls


def test_sync_claimed_loop_adapter():
    gateway,calls=fixture()
    model=SimpleNamespace(binding=SimpleNamespace(model_handle="handle"),router_alias="alias",provider_model="provider-model")
    assert gateway("token",model,PAYLOAD,5,CID,1)["usage"]["total_tokens"]==30
    assert len(calls)==2
