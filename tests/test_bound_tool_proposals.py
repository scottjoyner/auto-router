import asyncio
import copy
import time
from contextlib import asynccontextmanager

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from auto_router.bound_attempt_broker import BoundAttemptClient, BoundReceipt, PreparedProviderRequest
from auto_router.bound_provider_gateway import BoundProviderGateway, DispatchHold, DispatchIntent, ProviderTarget
from auto_router.bound_tool_proposals import ToolProposalError, ToolProposalPolicy
from auto_router.tool_handoff_publication import SignedToolPublisher

TOOL = {"type": "function", "function": {"name": "read_trace", "parameters": {
    "type": "object", "properties": {"trace_id": {"type": "string", "minLength": 1},
                                    "limit": {"type": "integer", "minimum": 1, "maximum": 20}},
    "required": ["trace_id"], "additionalProperties": False}}}
POLICY = ToolProposalPolicy.from_definitions([TOOL])
TARGET = ProviderTarget("https://model.invalid/v1/chat/completions", "runtime", "lfm3", "a"*64)
CALL = {"id": "call_1", "type": "function", "function": {
    "name": "read_trace", "arguments": '{"trace_id":"synthetic","limit":2}'}}


def response(call=CALL, finish="tool_calls"):
    return {"model": "lfm3", "choices": [{"finish_reason": finish, "message": {
        "role": "assistant", "content": None, "tool_calls": [call]}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5}}


def fixture(*, update=None, reply=None, policy=POLICY, revoke_scope=None, missing_scope=False,
            missing_publisher=False, bad_receipt=False):
    payload = {"messages": [{"role": "user", "content": "Read synthetic trace"}],
               "tools": [TOOL], "max_tokens": 16, "stream": False, **(update or {})}
    prepared = PreparedProviderRequest.prepare(runtime_id="runtime", provider_model="lfm3",
        artifact_sha256="a"*64, route="chat_completions", payload=payload)
    intent = DispatchIntent("synthetic.executor.token", "r1", "local/lfm3", 100, 16, prepared,
                            BoundReceipt("r1", 1, prepared.binding.digest, "reserved"))
    events = []

    class Lease:
        async def assert_current(self, intent, target):
            events.append("current")

        async def assert_tool_scope(self, intent, target, names):
            assert names == ("read_trace",)
            events.append("scope")
            if events.count("scope") == revoke_scope:
                raise RuntimeError("synthetic scope revoked")

    class NoToolLease:
        async def assert_current(self, intent, target):
            events.append("current")

    @asynccontextmanager
    async def authority(intent, target):
        yield NoToolLease() if missing_scope else Lease()

    def broker(request):
        events.append("consume")
        return httpx.Response(200, json={"request_id": "r1", "attempt": 1, "status": "consumed",
            "binding_sha256": prepared.binding.digest, "dispatch_authorized": False})

    def provider(request):
        events.append("provider")
        assert request.content == prepared.body
        return httpx.Response(200, json=response() if reply is None else reply)

    client = BoundAttemptClient(endpoint="https://broker.invalid/api/executor/attempts/v2/consume",
        role="consume", service_token="synthetic-consume-credential-only", transport=httpx.MockTransport(broker))
    async def sink(material, token):
        events.append("publish")
        assert token == intent.executor_token
        return {"proposal_sha256": material.proposal_sha256,
                "status": "unknown" if bad_receipt else "recorded", "execution_authorized": False}

    publisher = SignedToolPublisher(authority_id="lab", producer_id="gateway",
        signer=Ed25519PrivateKey.generate(), sink=sink,
        verify_executor=lambda _: dict(task_id="task", claim_id="claim", owner_issuer="issuer",
            owner_subject="owner", agent_id="agent", projection_generation=1,
            scopes=["inference"], allowed_tools=["read_trace"], exp=int(time.time())+120))
    gateway = BoundProviderGateway(target=TARGET, consume_client=client, authority=authority,
                                   transport=httpx.MockTransport(provider), tool_policy=policy,
                                   tool_publisher=None if missing_publisher else publisher)
    return gateway, intent, events


def test_approved_function_proposal_exact_bytes_and_scope():
    gateway, intent, events = fixture()
    assert asyncio.run(gateway.execute(intent)) == response()
    assert events == ["current", "scope", "consume", "current", "scope", "provider",
                      "current", "scope", "publish", "current", "scope"]


@pytest.mark.parametrize("at", [1, 2, 3, 4])
def test_revoked_scope_blocks_consumption_dispatch_or_publication(at):
    gateway, intent, events = fixture(revoke_scope=at)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(intent))
    assert events.count("consume") == int(at >= 2)
    assert events.count("provider") == int(at >= 3)
    assert events.count("publish") == int(at == 4)


def test_missing_independent_tool_scope_denied_before_consumption():
    gateway, intent, events = fixture(missing_scope=True)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(intent))
    assert events == ["current"]


@pytest.mark.parametrize("update", [
    {"tools": []}, {"tools": [TOOL, TOOL]}, {"parallel_tool_calls": True}, {"n": True},
    {"tool_choice": {"type": "function", "function": {"name": "other"}}},
    {"tools": [{"type": "web_search"}]}, {"function_call": "auto"},
])
def test_bad_tool_request_never_consumes(update):
    gateway, intent, events = fixture(update=update)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(intent))
    assert events == []


def test_changed_schema_denied_before_consumption():
    changed = copy.deepcopy(TOOL)
    changed["function"]["parameters"]["additionalProperties"] = True
    gateway, intent, events = fixture(update={"tools": [changed]})
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(intent))
    assert events == []


@pytest.mark.parametrize("arguments", ['{}', '{"trace_id":2}', '{"trace_id":"x","limit":21}',
    '{"trace_id":"x","unknown":1}', '{"trace_id":"a","trace_id":"b"}', '[]',
    '{"trace_id":"x","limit":NaN}', '{"trace_id":"x","limit":1e999}', 'not json',
    '{"trace_id":"'+('x'*8193)+'"}'])
def test_bad_arguments_hold_after_one_provider_call(arguments):
    call = {**CALL, "function": {**CALL["function"], "arguments": arguments}}
    gateway, intent, events = fixture(reply=response(call))
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(intent))
    assert events.count("consume") == events.count("provider") == 1


@pytest.mark.parametrize("call", [{**CALL, "function": {**CALL["function"], "name": "other"}},
    {**CALL, "type": "web_search"}, {**CALL, "id": "bad id"}])
def test_unapproved_tool_call_held(call):
    gateway, intent, events = fixture(reply=response(call))
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(intent))
    assert events.count("provider") == 1


def test_unsolicited_tool_call_without_tools_is_held():
    from test_bound_provider_gateway import fixture as plain_fixture, INTENT, RESPONSE
    reply = copy.deepcopy(RESPONSE)
    reply["choices"][0]["message"]["tool_calls"] = [CALL]
    gateway, events = plain_fixture(result=reply)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(INTENT))
    assert events.count("provider") == 1


def test_tool_response_disallowed_for_tool_choice_none():
    gateway, intent, events = fixture(update={"tool_choice": "none"})
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(intent))
    assert events.count("provider") == 1


def test_required_tool_response_missing_is_held():
    reply = response()
    reply["choices"][0]["message"]["tool_calls"] = []
    reply["choices"][0]["finish_reason"] = "stop"
    gateway, intent, events = fixture(update={"tool_choice": "required"}, reply=reply)
    with pytest.raises(DispatchHold):
        asyncio.run(gateway.execute(intent))
    assert events.count("provider") == 1


def test_schema_reference_rejected():
    changed = copy.deepcopy(TOOL)
    changed["function"]["parameters"]["properties"]["trace_id"] = {"$ref": "https://example.invalid/schema"}
    with pytest.raises(ToolProposalError):
        ToolProposalPolicy.from_definitions([changed])


def test_missing_publisher_denied_before_consumption():
    gateway, intent, events = fixture(missing_publisher=True)
    with pytest.raises(DispatchHold, match="tool_publication_required"):
        asyncio.run(gateway.execute(intent))
    assert events == []


def test_failed_publication_holds_result_without_retry():
    gateway, intent, events = fixture(bad_receipt=True)
    with pytest.raises(DispatchHold, match="dispatch_not_verified"):
        asyncio.run(gateway.execute(intent))
    assert events.count("consume") == events.count("provider") == events.count("publish") == 1


def test_plain_reply_with_tools_does_not_publish():
    reply = response()
    reply["choices"][0]["message"]["tool_calls"] = []
    reply["choices"][0]["message"]["content"] = "plain reply"
    reply["choices"][0]["finish_reason"] = "stop"
    gateway, intent, events = fixture(reply=reply)
    assert asyncio.run(gateway.execute(intent)) == reply
    assert "publish" not in events
