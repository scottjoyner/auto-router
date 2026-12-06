from types import SimpleNamespace as NS
from auto_router.mobile_execution_attribution import mobile_execution_attribution

CID="kmr:"+"a"*32
HANDLE="model:v1:"+"b"*32

def fixture():
    request=NS(metadata={"assistx_mobile_request_id":CID,"assistx_mobile_model_handle":HANDLE,
                         "assistx_artifact_fingerprint":"sha256:fixture","assistx_executor":{"claim_id":"fixture"}},
               stream=False,route="chat_completions",request_id="12345678-1234-1234-1234-123456789abc")
    provider=NS(id="provider-1",name="provider",node_id="node-1",runtime_instance_id="runtime-1",
                gateway_managed=False,type="lmstudio")
    model=NS(model_instance_id="instance-1",provider_model="fixture-model",artifact_fingerprint="sha256:fixture")
    response=NS(provider="provider",model="fixture-model",status_code=200,
                data={"model":"fixture-model","choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"private"}}],
                      "usage":{"prompt_tokens":0,"completion_tokens":10,"total_tokens":10}})
    return request,NS(provider=provider,model=model),response

def project(request,candidate,response):
    return mobile_execution_attribution(request,candidate,response,"mobile_exact_artifact",500)

def test_exact_attribution():
    result=project(*fixture())
    assert result["mobile_request_id"] == CID
    assert result["node_id"] == "node-1"
    assert result["usage"]["prompt_tokens"] == 0
    assert result["hardware_attested"] is False
    assert "private" not in str(result)

def test_provider_report_mismatch_is_not_attributed():
    request,candidate,response=fixture()
    response.data["model"]="different"
    assert project(request,candidate,response) is None

def test_broker_not_direct():
    request,candidate,response=fixture()
    candidate.provider.gateway_managed=True
    assert project(request,candidate,response) is None

def test_unknown_usage_is_not_zero():
    request,candidate,response=fixture()
    response.data["usage"]={"prompt_tokens":8,"completion_tokens":2,"total_tokens":99}
    result=project(request,candidate,response)
    assert result["usage"] is None and result["usage_source"] is None

def test_missing_runtime_identity_not_attributed():
    request,candidate,response=fixture()
    candidate.provider.node_id=None
    assert project(request,candidate,response) is None

def test_missing_executor_metadata_or_wrong_artifact_rejected():
    request,candidate,response=fixture()
    request.metadata.pop("assistx_executor")
    assert project(request,candidate,response) is None
    request,candidate,response=fixture()
    candidate.model.artifact_fingerprint="sha256:other"
    assert project(request,candidate,response) is None

def test_streaming_or_nonterminal_not_attributed():
    request,candidate,response=fixture()
    request.stream=True
    assert project(request,candidate,response) is None
    request,candidate,response=fixture()
    response.data["choices"][0]["finish_reason"]="tool_calls"
    assert project(request,candidate,response) is None
