"""V2 role-scoped reservation/consumption client, not dispatch authority."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Literal
from urllib.parse import urlsplit

import httpx

from .attempt_broker import ReservationDenied, ReservationHold, _identity, _unique_object

Role = Literal["reserve", "consume"]
_ROUTES = {"chat_completions", "responses", "completions", "embeddings"}
_HEX = re.compile(r"[0-9a-f]{64}\Z")
MAX_PROVIDER_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PhysicalBinding:
    runtime_id: str
    provider_model: str
    artifact_sha256: str
    payload_sha256: str
    route: str

    def __post_init__(self):
        if (not _identity(self.runtime_id) or not _identity(self.provider_model)
                or self.route not in _ROUTES
                or any(type(v) is not str or not _HEX.fullmatch(v)
                       for v in (self.artifact_sha256, self.payload_sha256))):
            raise ValueError("invalid_physical_binding")

    @property
    def digest(self) -> str:
        fields = ["dispatch/v1", self.runtime_id, self.provider_model,
                  self.artifact_sha256, self.payload_sha256, self.route]
        return hashlib.sha256(json.dumps(fields, ensure_ascii=False,
                             separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PreparedProviderRequest:
    binding: PhysicalBinding
    body: bytes

    def __post_init__(self):
        if (type(self.body) is not bytes or not 0 < len(self.body) <= MAX_PROVIDER_BYTES
                or hashlib.sha256(self.body).hexdigest() != self.binding.payload_sha256):
            raise ValueError("provider_payload_binding_mismatch")
        payload = json.loads(self.body, object_pairs_hook=_unique_object)
        if not isinstance(payload, dict) or payload.get("model") != self.binding.provider_model:
            raise ValueError("provider_model_binding_mismatch")

    @classmethod
    def prepare(cls, *, runtime_id: str, provider_model: str, artifact_sha256: str,
                route: str, payload: dict) -> PreparedProviderRequest:
        # These immutable bytes, not a reconstructed JSON object, must be sent
        # by a future trusted gateway. The artifact identity is supplied, not attested.
        body = json.dumps({**payload, "model": provider_model}, ensure_ascii=False,
                          allow_nan=False, separators=(",", ":")).encode("utf-8")
        binding = PhysicalBinding(runtime_id, provider_model, artifact_sha256,
                                  hashlib.sha256(body).hexdigest(), route)
        return cls(binding, body)


@dataclass(frozen=True, slots=True)
class BoundReceipt:
    request_id: str
    attempt: int
    binding_sha256: str
    status: Literal["reserved", "consumed"]

    @property
    def dispatch_authorized(self) -> bool:
        return False


class BoundAttemptClient:
    def __init__(self, *, endpoint: str, role: Role, service_token: str,
                 timeout_seconds: float = 3, transport: httpx.AsyncBaseTransport | None = None):
        url = urlsplit(endpoint)
        if (role not in ("reserve", "consume") or url.scheme != "https" or not url.hostname
                or url.username is not None or url.password is not None or url.query or url.fragment
                or url.path != f"/api/executor/attempts/v2/{role}"):
            raise ValueError("invalid_bound_broker_endpoint")
        if (type(service_token) is not str or not 32 <= len(service_token) <= 4096
                or any(not 33 <= ord(c) <= 126 for c in service_token)):
            raise ValueError("invalid_bound_broker_credential")
        if not 0 < timeout_seconds <= 10:
            raise ValueError("invalid_bound_broker_timeout")
        self._endpoint, self._role, self._token = endpoint, role, service_token
        self._timeout, self._transport = timeout_seconds, transport

    async def submit(self, *, executor_token: str, request_id: str, model: str,
                     input_tokens: int, output_tokens: int,
                     prepared: PreparedProviderRequest) -> BoundReceipt:
        if (not _identity(request_id) or not _identity(model)
                or type(executor_token) is not str or not 1 <= len(executor_token) <= 16384
                or any(not 33 <= ord(c) <= 126 for c in executor_token)
                or any(type(n) is not int or not 1 <= n <= 10**9
                       for n in (input_tokens, output_tokens))
                or not isinstance(prepared, PreparedProviderRequest)):
            raise ValueError("invalid_bound_request")
        payload = dict(executor_token=executor_token, request_id=request_id, model=model,
                       input_tokens=input_tokens, output_tokens=output_tokens,
                       dispatch=asdict(prepared.binding))
        status = "reserved" if self._role == "reserve" else "consumed"
        try:
            async with asyncio.timeout(self._timeout), httpx.AsyncClient(
                timeout=self._timeout, follow_redirects=False, trust_env=False,
                transport=self._transport,
            ) as client, client.stream(
                "POST", self._endpoint, json=payload,
                headers={"Authorization": "Bearer " + self._token, "Accept-Encoding": "identity"},
            ) as response:
                if response.status_code in {401, 403, 409, 422}:
                    raise ReservationDenied("bound_attempt_refused")
                if response.status_code != 200:
                    raise ReservationHold("bound_attempt_outcome_unknown")
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise ReservationHold("invalid_bound_receipt")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > 4096:
                        raise ReservationHold("invalid_bound_receipt")
        except (httpx.HTTPError, TimeoutError):
            raise ReservationHold("bound_attempt_outcome_unknown") from None
        try:
            data = json.loads(body, object_pairs_hook=_unique_object)
        except (ValueError, UnicodeError):
            raise ReservationHold("invalid_bound_receipt") from None
        if (not isinstance(data, dict)
                or set(data) != {"request_id", "attempt", "binding_sha256", "status", "dispatch_authorized"}
                or data["request_id"] != request_id or data["status"] != status
                or data["binding_sha256"] != prepared.binding.digest
                or data["dispatch_authorized"] is not False
                or type(data["attempt"]) is not int or not 1 <= data["attempt"] <= 100_000):
            raise ReservationHold("invalid_bound_receipt")
        return BoundReceipt(request_id, data["attempt"], prepared.binding.digest, status)
