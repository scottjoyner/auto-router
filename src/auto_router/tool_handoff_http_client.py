"""Bounded HTTPS sink for signed tool proposals; no tool execution authority."""
from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from .tool_handoff_producer import HandoffHold, HandoffMaterial, canonical, unique

PATH = "/api/executor/tool-proposals/v1/record"
MAX_WIRE = 3 * 1024 * 1024
MAX_RECEIPT = 4096


def encode_envelope(material: HandoffMaterial, executor_token: str) -> bytes:
    if (not isinstance(material, HandoffMaterial) or type(executor_token) is not str
            or not 1 <= len(executor_token) <= 16384
            or any(not 33 <= ord(c) <= 126 for c in executor_token)):
        raise HandoffHold("invalid_handoff_material")
    fields = {"proposal_b64": (material.proposal_json, 32768),
              "handoff_b64": (material.handoff_json, 4096),
              "signature_b64": (material.signature, 64),
              "response_b64": (material.response_bytes, 2 * 1024 * 1024)}
    if (any(type(raw) is not bytes or not 0 < len(raw) <= limit
            for raw, limit in fields.values()) or len(material.signature) != 64):
        raise HandoffHold("invalid_handoff_material")
    envelope = {name: base64.b64encode(raw).decode("ascii")
                for name, (raw, _) in fields.items()}
    body = canonical(dict(envelope, executor_token=executor_token))
    if len(body) > MAX_WIRE:
        raise HandoffHold("handoff_wire_too_large")
    return body


class ToolHandoffHTTPClient:
    """Explicit deployment-owned sink; sends once and never redirects or retries."""

    def __init__(self, *, endpoint: str, service_token: str, timeout_seconds: float = 3,
                 transport: httpx.AsyncBaseTransport | None = None):
        url = urlsplit(endpoint)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None or url.query or url.fragment or url.path != PATH):
            raise ValueError("invalid_handoff_endpoint")
        if (type(service_token) is not str or not 32 <= len(service_token) <= 4096
                or any(not 33 <= ord(c) <= 126 for c in service_token)
                or not 0 < timeout_seconds <= 10):
            raise ValueError("invalid_handoff_http_configuration")
        self._endpoint, self._token = endpoint, service_token
        self._timeout, self._transport = timeout_seconds, transport

    async def __call__(self, material: HandoffMaterial, executor_token: str) -> Mapping[str, Any]:
        body = encode_envelope(material, executor_token)
        try:
            async with asyncio.timeout(self._timeout), httpx.AsyncClient(
                timeout=self._timeout, follow_redirects=False, trust_env=False,
                transport=self._transport,
            ) as client, client.stream(
                "POST", self._endpoint, content=body,
                headers={"Authorization": "Bearer " + self._token,
                         "Content-Type": "application/json", "Accept-Encoding": "identity"},
            ) as response:
                if (response.status_code != 200
                        or response.headers.get_list("content-type") != ["application/json"]
                        or response.headers.get_list("content-encoding") not in ([], ["identity"])):
                    raise HandoffHold("handoff_http_outcome_unverified")
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=MAX_RECEIPT):
                    if len(raw) + len(chunk) > MAX_RECEIPT:
                        raise HandoffHold("handoff_http_receipt_invalid")
                    raw.extend(chunk)
            data = json.loads(raw, object_pairs_hook=unique)
            if (not isinstance(data, dict)
                    or set(data) != {"proposal_sha256", "status", "execution_authorized"}
                    or data["proposal_sha256"] != material.proposal_sha256
                    or data["status"] != "recorded" or data["execution_authorized"] is not False):
                raise HandoffHold("handoff_http_receipt_invalid")
            return data
        except HandoffHold:
            raise
        except Exception:
            raise HandoffHold("handoff_http_outcome_unverified") from None
