"""Opt-in reservation receipt client; never a provider-dispatch authority.

The AssistX broker persists spend but explicitly does not authorize dispatch.
No middleware or live routing path is enabled by importing this module.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx


class ReservationDenied(RuntimeError):
    """Broker explicitly refused the reservation."""


class ReservationHold(RuntimeError):
    """Reservation outcome unavailable or ambiguous; do not retry automatically."""


@dataclass(frozen=True, slots=True)
class ReservationReceipt:
    request_id: str
    attempt: int

    @property
    def dispatch_authorized(self) -> bool:
        return False


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_receipt_key")
        result[key] = value
    return result


def _identity(value: str) -> bool:
    return type(value) is str and 1 <= len(value) <= 300 and not any(
        ch.isspace() or ord(ch) < 33 for ch in value
    )


class AttemptBrokerClient:
    def __init__(
        self,
        *,
        endpoint: str,
        service_token: str,
        timeout_seconds: float = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        url = urlsplit(endpoint)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.path != "/api/executor/attempts/reserve"
            or url.query
            or url.fragment
        ):
            raise ValueError("invalid_attempt_broker_endpoint")
        if (
            type(service_token) is not str
            or not 32 <= len(service_token) <= 4096
            or any(not 33 <= ord(ch) <= 126 for ch in service_token)
        ):
            raise ValueError("invalid_attempt_broker_credential")
        if not 0 < timeout_seconds <= 10:
            raise ValueError("invalid_attempt_broker_timeout")
        self._endpoint = endpoint
        self._service_token = service_token
        self._timeout = timeout_seconds
        self._transport = transport

    async def reserve(
        self,
        *,
        executor_token: str,
        request_id: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
    ) -> ReservationReceipt:
        if (
            not _identity(request_id)
            or not _identity(model)
            or type(executor_token) is not str
            or not 1 <= len(executor_token) <= 16384
            or any(not 33 <= ord(ch) <= 126 for ch in executor_token)
            or any(type(n) is not int or not 1 <= n <= 10**9
                   for n in (input_tokens, output_tokens))
        ):
            raise ValueError("invalid_attempt_reservation_request")
        payload = {
            "executor_token": executor_token,
            "request_id": request_id,
            "model": model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
        try:
            async with asyncio.timeout(self._timeout), httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client, client.stream(
                "POST", self._endpoint, json=payload,
                headers={"Authorization": "Bearer " + self._service_token,
                         "Accept-Encoding": "identity"},
            ) as response:
                if response.status_code in {401, 403, 409, 422}:
                    raise ReservationDenied("attempt_reservation_refused")
                if response.status_code != 200:
                    raise ReservationHold("attempt_reservation_outcome_unknown")
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise ReservationHold("invalid_attempt_reservation_receipt")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    body.extend(chunk)
                    if len(body) > 4096:
                        raise ReservationHold("invalid_attempt_reservation_receipt")
        except (httpx.HTTPError, TimeoutError):
            raise ReservationHold("attempt_reservation_outcome_unknown") from None
        try:
            data = json.loads(body, object_pairs_hook=_unique_object)
        except (ValueError, UnicodeError):
            raise ReservationHold("invalid_attempt_reservation_receipt") from None
        if (
            not isinstance(data, dict)
            or set(data) != {"request_id", "attempt", "status", "dispatch_authorized"}
            or data["request_id"] != request_id
            or data["status"] != "reserved"
            or data["dispatch_authorized"] is not False
            or type(data["attempt"]) is not int
            or not 1 <= data["attempt"] <= 100_000
        ):
            raise ReservationHold("invalid_attempt_reservation_receipt")
        return ReservationReceipt(request_id, data["attempt"])
