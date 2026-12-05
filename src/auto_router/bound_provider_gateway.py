"""Opt-in nonstreaming provider boundary; independent authority is mandatory.

A broker receipt alone grants no dispatch permission. The injected authority
must hold an independently authenticated, exclusive runtime/claim fence and
verify actual artifact custody and exact request token limits. No production
route installs this gateway, and no default authority is supplied.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from .attempt_broker import _unique_object
from .bound_attempt_broker import BoundAttemptClient, BoundReceipt, PreparedProviderRequest
from .bound_tool_proposals import ToolProposalPolicy, reject_unsolicited_tools
from .tool_handoff_publication import SignedToolPublisher

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class DispatchHold(RuntimeError):
    """No verified terminal result; never automatically dispatch again."""


@dataclass(frozen=True, slots=True)
class ProviderTarget:
    endpoint: str
    runtime_id: str
    provider_model: str
    artifact_sha256: str
    service_token: str | None = field(default=None, repr=False)

    def __post_init__(self):
        url = urlsplit(self.endpoint)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None or url.query or url.fragment
                or url.path != "/v1/chat/completions"):
            raise ValueError("invalid_provider_endpoint")
        if self.service_token is not None and (
                not 1 <= len(self.service_token) <= 4096
                or any(not 33 <= ord(c) <= 126 for c in self.service_token)):
            raise ValueError("invalid_provider_credential")


@dataclass(frozen=True, slots=True)
class DispatchIntent:
    executor_token: str = field(repr=False)
    request_id: str
    model: str
    input_tokens: int
    output_tokens: int
    prepared: PreparedProviderRequest = field(repr=False)
    reservation: BoundReceipt


class AuthorityLease(Protocol):
    async def assert_current(self, intent: DispatchIntent, target: ProviderTarget) -> None: ...

    async def assert_tool_scope(self, intent: DispatchIntent, target: ProviderTarget,
                                names: tuple[str, ...]) -> None: ...


Authority = Callable[[DispatchIntent, ProviderTarget], AbstractAsyncContextManager[AuthorityLease]]


class BoundProviderGateway:
    def __init__(self, *, target: ProviderTarget, consume_client: BoundAttemptClient,
                 authority: Authority, timeout_seconds: float = 60,
                 transport: httpx.AsyncBaseTransport | None = None,
                 tool_policy: ToolProposalPolicy | None = None,
                 tool_publisher: SignedToolPublisher | None = None):
        if not callable(authority) or not 0 < timeout_seconds <= 300:
            raise ValueError("independent_dispatch_authority_required")
        self._target = target
        self._consume = consume_client
        self._authority = authority
        self._timeout = timeout_seconds
        self._transport = transport
        self._tool_policy = tool_policy
        self._tool_publisher = tool_publisher

    def _validate(self, intent: DispatchIntent) -> tuple[str, ...]:
        binding = intent.prepared.binding
        receipt = intent.reservation
        target = self._target
        if (binding.route != "chat_completions" or binding.runtime_id != target.runtime_id
                or binding.provider_model != target.provider_model
                or binding.artifact_sha256 != target.artifact_sha256
                or receipt.request_id != intent.request_id or receipt.status != "reserved"
                or receipt.binding_sha256 != binding.digest or receipt.dispatch_authorized is not False
                or type(receipt.attempt) is not int or not 1 <= receipt.attempt <= 100_000
                or type(intent.output_tokens) is not int or not 1 <= intent.output_tokens <= 10**9):
            raise DispatchHold("dispatch_binding_mismatch")
        payload = json.loads(intent.prepared.body, object_pairs_hook=_unique_object)
        # Only this bounded, nonstreaming route is supported. No contradictory
        # output limit fields or provider-side tool effects are accepted here.
        if (payload.get("stream", False) is not False
                or type(payload.get("max_tokens")) is not int
                or payload["max_tokens"] != intent.output_tokens
                or "max_completion_tokens" in payload or "functions" in payload
                or "function_call" in payload):
            raise DispatchHold("unsupported_provider_request")
        if "tools" in payload:
            if self._tool_policy is None:
                raise DispatchHold("unsupported_provider_request")
            if self._tool_publisher is None:
                raise DispatchHold("tool_publication_required")
            try:
                return self._tool_policy.requested(payload)
            except Exception:
                raise DispatchHold("tool_request_not_approved") from None
        if "tool_choice" in payload or "parallel_tool_calls" in payload:
            raise DispatchHold("unsupported_provider_request")
        return ()

    async def _assert_authority(self, lease: AuthorityLease, intent: DispatchIntent,
                                names: tuple[str, ...]) -> None:
        await lease.assert_current(intent, self._target)
        if names:
            # The registry is not claim authority. A separate independently
            # authenticated lease must confirm the claim's signed tool scope.
            await lease.assert_tool_scope(intent, self._target, names)

    async def execute(self, intent: DispatchIntent) -> dict:
        names = self._validate(intent)
        # Authority is supplied only by the trusted deployment, not by request
        # metadata. It must be held across consumption and the network effect.
        try:
            async with asyncio.timeout(self._timeout), self._authority(intent, self._target) as lease:
                await self._assert_authority(lease, intent, names)
                consumed = await self._consume.submit(
                    executor_token=intent.executor_token, request_id=intent.request_id,
                    model=intent.model, input_tokens=intent.input_tokens,
                    output_tokens=intent.output_tokens, prepared=intent.prepared,
                )
                if (consumed.status != "consumed" or consumed.request_id != intent.request_id
                        or consumed.binding_sha256 != intent.prepared.binding.digest
                        or consumed.attempt != intent.reservation.attempt
                        or consumed.dispatch_authorized is not False):
                    raise DispatchHold("consumption_receipt_mismatch")
                await self._assert_authority(lease, intent, names)
                result = await self._send_exact(intent)
                if names and self._tool_policy is not None:
                    payload = json.loads(intent.prepared.body, object_pairs_hook=_unique_object)
                    self._tool_policy.validate_response(payload, result, names)
                else:
                    reject_unsolicited_tools(result)
                await self._assert_authority(lease, intent, names)
                if names and result["choices"][0]["message"].get("tool_calls"):
                    if self._tool_publisher is None or self._tool_policy is None:
                        raise DispatchHold("tool_publication_required")
                    await self._tool_publisher.publish(intent, result, self._tool_policy)
                    await self._assert_authority(lease, intent, names)
                return result
        except DispatchHold:
            raise
        except Exception:
            # Includes a refused or ambiguous consumption; never retry/fallback.
            raise DispatchHold("dispatch_not_verified") from None

    async def _send_exact(self, intent: DispatchIntent) -> dict:
        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
        if self._target.service_token is not None:
            headers["Authorization"] = "Bearer " + self._target.service_token
        async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=False,
                                     trust_env=False, transport=self._transport) as client:
            async with client.stream("POST", self._target.endpoint, headers=headers,
                                     content=intent.prepared.body) as response:
                if response.status_code != 200 or response.headers.get(
                        "Content-Encoding", "identity").lower() != "identity":
                    raise DispatchHold("provider_outcome_unverified")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise DispatchHold("provider_response_too_large")
        data = json.loads(body, object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or data.get("model") != self._target.provider_model:
            raise DispatchHold("provider_model_mismatch")
        usage = data.get("usage")
        if (not isinstance(usage, dict) or type(usage.get("prompt_tokens")) is not int
                or type(usage.get("completion_tokens")) is not int
                or not 0 <= usage["prompt_tokens"] <= intent.input_tokens
                or not 0 <= usage["completion_tokens"] <= intent.output_tokens
                or not isinstance(data.get("choices"), list) or not data["choices"]):
            raise DispatchHold("provider_usage_unverified")
        return data
