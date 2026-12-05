"""Publish signed tool proposals before returning them to the agent.

The sink is a deployment-owned authenticated transport, not a tool executor.
An absent, ambiguous or mismatched receipt is a hard hold, with no retry.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .tool_handoff_producer import HandoffHold, HandoffMaterial, build_handoff, canonical, identity

if TYPE_CHECKING:
    from .bound_provider_gateway import DispatchIntent
    from .bound_tool_proposals import ToolProposalPolicy

Sink = Callable[[HandoffMaterial, str], Awaitable[Mapping[str, Any]]]


class SignedToolPublisher:
    """Explicit signer, claim verifier and sink; no implicit network or authority."""

    def __init__(self, *, authority_id: str, producer_id: str, signer: Ed25519PrivateKey,
                 verify_executor: Callable[[str], Mapping[str, Any]], sink: Sink,
                 timeout_seconds: float = 3):
        if (not identity(authority_id) or not identity(producer_id)
                or not isinstance(signer, Ed25519PrivateKey) or not callable(verify_executor)
                or not callable(sink) or not 0 < timeout_seconds <= 10):
            raise ValueError("invalid_tool_publication_configuration")
        self._authority_id, self._producer_id = authority_id, producer_id
        self._signer, self._verify_executor = signer, verify_executor
        self._sink, self._timeout = sink, timeout_seconds

    async def publish(self, intent: DispatchIntent, response: dict,
                      policy: ToolProposalPolicy) -> str:
        try:
            payload = json.loads(intent.prepared.body)

            def validate(p: dict, r: dict) -> None:
                policy.validate_response(p, r, policy.requested(p))

            material = build_handoff(
                authority_id=self._authority_id, producer_id=self._producer_id,
                signer=self._signer, request_id=intent.request_id,
                binding_sha256=intent.prepared.binding.digest, executor_token=intent.executor_token,
                payload=payload, response=response, verify_executor=self._verify_executor,
                validate_proposal=validate,
            )
            async with asyncio.timeout(self._timeout):
                receipt = await self._sink(material, intent.executor_token)
            if (not isinstance(receipt, Mapping)
                    or set(receipt) != {"proposal_sha256", "status", "execution_authorized"}
                    or receipt["proposal_sha256"] != material.proposal_sha256
                    or receipt["status"] != "recorded" or receipt["execution_authorized"] is not False
                    or canonical(response) != material.response_bytes):
                raise HandoffHold("tool_publication_receipt_invalid")
            return material.proposal_sha256
        except HandoffHold:
            raise
        except Exception:
            raise HandoffHold("tool_publication_unverified") from None
