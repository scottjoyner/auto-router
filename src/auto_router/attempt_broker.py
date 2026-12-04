"""Client for the opt-in AssistX durable attempt reservation broker.

A spent reservation is deliberately NOT dispatch authorization. This module
does not install middleware, enable strict-owner inference, or retry requests.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

MAX_RESPONSE = 4096


class AttemptBrokerHold(RuntimeError):
    """No usable reservation receipt; the request may already have been spent."""


@dataclass(frozen=True)
class ReservationReceipt:
    request_id: str
    attempt: int
    dispatch_authorized: bool = False


class AttemptBrokerClient:
    def __init__(
        self,
        base_url: str,
        service_token: str,
        *,
        timeout_seconds: float = 3,
        allow_loopback_http: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        parsed = urlsplit(base_url)
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/")
            or not (
                parsed.scheme == "https"
                or (
                    allow_loopback_http
                    and parsed.scheme == "http"
                    and parsed.hostname in {"127.0.0.1", "::1"}
                )
            )
        ):
            raise ValueError("invalid_attempt_broker_origin")
        if (
            not isinstance(service_token, str)
            or not 32 <= len(service_token) <= 4096
            or any(not 33 <= ord(c) <= 126 for c in service_token)
            or not 0 < timeout_seconds <= 10
        ):
            raise ValueError("invalid_attempt_broker_configuration")
        self._url = base_url.rstrip("/") + "/api/executor/attempts/reserve"
        self._service_token = service_token
        self._timeout = timeout_seconds
        self._transport = transport

    async def reserve(
        self,
        executor_token: str,
        *,
        request_id: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
    ) -> ReservationReceipt:
        for value, maximum in ((executor_token, 16384), (request_id, 300), (model, 300)):
            if (
                type(value) is not str
                or not 1 <= len(value) <= maximum
                or any(c.isspace() for c in value)
            ):
                raise ValueError("invalid_attempt_request_identity")
        if any(type(n) is not int or not 1 <= n <= 10**9 for n in (input_tokens, output_tokens)):
            raise ValueError("invalid_attempt_request_budget")
        body = {
            "executor_token": executor_token,
            "request_id": request_id,
            "model": model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
        try:
            # One bounded request, no redirects, no ambient proxy, no retries.
            async with (
                asyncio.timeout(self._timeout),
                httpx.AsyncClient(
                    timeout=self._timeout,
                    transport=self._transport,
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
            ):
                async with client.stream(
                    "POST",
                    self._url,
                    headers={"Authorization": f"Bearer {self._service_token}"},
                    json=body,
                ) as response:
                    if response.status_code != 200:
                        raise AttemptBrokerHold("reservation_not_confirmed")
                    data = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=MAX_RESPONSE):
                        if len(data) + len(chunk) > MAX_RESPONSE:
                            raise AttemptBrokerHold("reservation_response_too_large")
                        data.extend(chunk)
            result = json.loads(data)
        except (TimeoutError, httpx.HTTPError, ValueError, UnicodeError):
            raise AttemptBrokerHold("reservation_outcome_unconfirmed") from None
        if (
            not isinstance(result, dict)
            or set(result) != {"request_id", "attempt", "status", "dispatch_authorized"}
            or result["request_id"] != request_id
            or result["status"] != "reserved"
            or result["dispatch_authorized"] is not False
            or type(result["attempt"]) is not int
            or not 1 <= result["attempt"] <= 100_000
        ):
            raise AttemptBrokerHold("reservation_receipt_invalid")
        return ReservationReceipt(request_id, result["attempt"])
