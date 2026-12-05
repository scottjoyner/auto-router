"""Compose the existing V2 attempt client with an independently owned gateway.

This adapter is not a slot authority and never calls the consume endpoint.
The resource owner receives the exact reserved bytes and must independently
consume the same binding, fence physical execution and attest the terminal
response. A missing or ambiguous result stops the loop without retry.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import re
import time
from typing import Callable

from .bound_attempt_broker import BoundAttemptClient, BoundReceipt, PreparedProviderRequest
from .attempt_broker import _unique_object


class LoopGatewayHold(RuntimeError):
    pass


@dataclass(frozen=True)
class LoopTarget:
    model_handle: str
    router_alias: str
    runtime_id: str
    provider_model: str
    artifact_sha256: str
    qualified_context_tokens: int


@dataclass(frozen=True)
class OwnerTerminal:
    consumed: BoundReceipt
    response_bytes: bytes
    attestation: object


class BoundLoopGateway:
    def __init__(self, *, target: LoopTarget, reservation_client,
                 authorize: Callable, count_tokens: Callable,
                 owner_dispatch: Callable, verify_terminal: Callable):
        if (not isinstance(target, LoopTarget)
                or not all(isinstance(v,str) and 1<=len(v)<=256 for v in
                           (target.model_handle,target.router_alias,target.runtime_id,target.provider_model))
                or not isinstance(target.artifact_sha256,str)
                or not re.fullmatch(r"[0-9a-f]{64}",target.artifact_sha256)
                or type(target.qualified_context_tokens) is not int or target.qualified_context_tokens<1
                or not isinstance(reservation_client,BoundAttemptClient) or reservation_client._role != "reserve"
                or not all(callable(v) for v in (authorize,count_tokens,owner_dispatch,verify_terminal))):
            raise ValueError("invalid bound loop gateway configuration")
        self.target=target
        self.reservation_client=reservation_client
        self.authorize=authorize
        self.count_tokens=count_tokens
        self.owner_dispatch=owner_dispatch
        self.verify_terminal=verify_terminal

    def __call__(self, executor_token, model, payload, timeout_seconds, correlation_id, round_index):
        """Synchronous worker adapter for AssistX's claimed-loop contract."""
        if getattr(model,"provider_model",None)!=self.target.provider_model:
            raise LoopGatewayHold("provider model binding mismatch")
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise LoopGatewayHold("use async execute from an event loop")
        return asyncio.run(self.execute(executor_token=executor_token,
            model_handle=model.binding.model_handle,router_alias=model.router_alias,
            payload=payload,timeout_seconds=timeout_seconds,correlation_id=correlation_id,
            round_index=round_index))

    async def execute(self, *, executor_token, model_handle, router_alias,
                      payload, timeout_seconds, correlation_id, round_index):
        target=self.target
        if (not isinstance(executor_token,str) or not 1<=len(executor_token)<=16384
                or model_handle!=target.model_handle or router_alias!=target.router_alias
                or not isinstance(correlation_id,str) or not re.fullmatch(r"agentloop:[0-9a-f]{64}",correlation_id)
                or type(round_index) is not int or not 1<=round_index<=6
                or type(timeout_seconds) not in (int,float) or not 0<timeout_seconds<=900):
            raise LoopGatewayHold("loop binding invalid")
        if (not isinstance(payload,dict) or set(payload)!={"model","messages","max_tokens","stream","temperature"}
                or payload["model"]!=target.provider_model or payload["stream"] is not False
                or not isinstance(payload["messages"],list) or len(payload["messages"])!=2
                or any(not isinstance(m,dict) or set(m)!={"role","content"}
                       or not isinstance(m["content"],str) for m in payload["messages"])
                or [m["role"] for m in payload["messages"]]!=["system","user"]
                or type(payload["max_tokens"]) is not int or not 1<=payload["max_tokens"]<=32768
                or type(payload["temperature"]) not in (int,float) or not 0<=payload["temperature"]<=2):
            raise LoopGatewayHold("loop request invalid")
        deadline=time.monotonic()+timeout_seconds
        # Stable per claim and round; independent of token refresh or retries.
        request_id="loop:"+hashlib.sha256(f"{correlation_id}:{round_index}".encode()).hexdigest()

        def current():
            if time.monotonic()>=deadline or self.authorize(executor_token,target,request_id) is not True:
                raise LoopGatewayHold("loop authorization unavailable")

        def matches(receipt,status):
            return (isinstance(receipt,BoundReceipt) and receipt.request_id==request_id
                    and receipt.binding_sha256==prepared.binding.digest
                    and receipt.status==status and receipt.dispatch_authorized is False
                    and type(receipt.attempt) is int and 1<=receipt.attempt<=100000)
        try:
            current()
            prepared=PreparedProviderRequest.prepare(runtime_id=target.runtime_id,
                provider_model=target.provider_model,artifact_sha256=target.artifact_sha256,
                route="chat_completions",payload=payload)
            # Count the exact provider request bytes with the qualified serving
            # tokenizer, including its real chat template.
            output_tokens=json.loads(prepared.body)["max_tokens"]
            input_tokens=self.count_tokens(target,prepared.body)
            if (type(input_tokens) is not int or input_tokens<1
                    or input_tokens+output_tokens>target.qualified_context_tokens):
                raise LoopGatewayHold("qualified context exceeded")
            current()
            async with asyncio.timeout(max(0,deadline-time.monotonic())):
                reserved=await self.reservation_client.submit(executor_token=executor_token,
                    request_id=request_id,model=target.router_alias,input_tokens=input_tokens,
                    output_tokens=output_tokens,prepared=prepared)
                if not matches(reserved,"reserved"):
                    raise LoopGatewayHold("bound reservation mismatch")
                current()
                # The owner MUST independently consume, admit and execute.
                # No provider URL or consume credential is present here.
                result=await self.owner_dispatch(executor_token,target,prepared,reserved,deadline)
                if (not isinstance(result,OwnerTerminal) or not matches(result.consumed,"consumed")
                        or result.consumed.attempt!=reserved.attempt
                        or type(result.response_bytes) is not bytes
                        or not 0<len(result.response_bytes)<=2*1024*1024):
                    raise LoopGatewayHold("terminal binding unavailable")
                current()
                if self.verify_terminal(target,prepared,reserved,result) is not True:
                    raise LoopGatewayHold("independent terminal verification failed")
                current()
                response=json.loads(result.response_bytes,object_pairs_hook=_unique_object)
                choices=response.get("choices") if isinstance(response,dict) else None
                if (not isinstance(response,dict) or response.get("model")!=target.provider_model
                        or not isinstance(choices,list) or len(choices)!=1 or not isinstance(choices[0],dict)
                        or choices[0].get("finish_reason")!="stop"):
                    raise LoopGatewayHold("terminal completion invalid")
                message=choices[0].get("message")
                if (not isinstance(message,dict) or message.get("role")!="assistant"
                        or "tool_calls" in message or "function_call" in message
                        or not isinstance(message.get("content"),str) or not message["content"].strip()):
                    raise LoopGatewayHold("terminal message invalid")
                current()
                return response
        except LoopGatewayHold:
            raise
        except Exception:
            raise LoopGatewayHold("bound loop outcome unconfirmed") from None
