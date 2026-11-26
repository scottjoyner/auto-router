import asyncio
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException
from auto_router import main as m
from auto_router.claim_fence import ExecutorClaimFenceError, ExecutorClaimStatusUnavailable
from auto_router.circuit_breaker import CircuitBreakerManager
from auto_router.models import RouterRequest


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("error,code", [
    (ExecutorClaimStatusUnavailable("HTTP 401 private diagnostic"), "executor_claim_status_unavailable"),
    (ExecutorClaimFenceError("revoked private diagnostic"), "executor_claim_unavailable"),
])
def test_claim_failure_does_not_poison_provider_or_retry(monkeypatch, stream, error, code):
    calls=[]
    candidate=lambda name: NS(provider=NS(name=name),model=NS(alias="model",provider_model="model"))
    a,b=candidate("first"),candidate("second")
    stage=NS(candidates=[a,b],purpose=NS(value="test"),optional=False)
    policy=NS(plan=lambda r:NS(profile_name="test",stages=[stage]),mark_planned_end=lambda o:None,
              mark_inflight_start=lambda o:calls.append(("start",o)),
              mark_inflight_end=lambda o:calls.append(("end",o)))
    quota=NS(estimate=lambda *a:1,reserve=lambda *a:True,release=lambda *a:calls.append(("release",a[0].name)))
    state=NS(policy_engine=policy,context=None,quota=quota,circuits=CircuitBreakerManager())
    monkeypatch.setattr(m,"state",state)
    monkeypatch.setattr(m,"_fleet_health_map",lambda:{})
    monkeypatch.setattr(m,"_apply_power_tiers_to_policy",lambda:None)
    monkeypatch.setattr(m,"_candidate_allowed",lambda *a:True)
    monkeypatch.setattr(m,"enqueue_route_decision_event",lambda *a,**k:None)
    monkeypatch.setattr(m,"build_provider",lambda *a,**k:None)
    monkeypatch.setattr(m,"_gateway_route_context",lambda *a:None)
    monkeypatch.setattr(m,"_record_usage",lambda *a,**k:pytest.fail("no inference receipt"))
    async def rejected(*args,**kwargs): raise error
    monkeypatch.setattr(m,"_dispatch",rejected)
    monkeypatch.setattr(m,"_dispatch_stream",rejected)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(m._execute(RouterRequest(request_id="test",route="chat_completions",stream=stream)))
    assert exc.value.status_code==503 and exc.value.detail=={"error":code}
    assert calls==[("start","first/model"),("end","first/model"),("release","first")]
    assert state.circuits.snapshot()==[]
    assert state.claim_fence_rejections==1
    assert hasattr(state,"claim_status_last_failure")==isinstance(error,ExecutorClaimStatusUnavailable)
