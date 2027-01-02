from __future__ import annotations

from datetime import datetime, timezone
import uuid
from dataclasses import dataclass
from typing import Any

import httpx

from auto_router.event_outbox import EventOutbox
from auto_router.assistx_service_transport import EVENT_PATH, scoped_headers
from auto_router.contracts_shim import SCHEMA_VERSION


@dataclass
class DispatchResult:
    event_id: str
    status: str
    delivered: bool
    retry: bool
    error: str | None = None
    status_code: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "status": self.status,
            "delivered": self.delivered,
            "retry": self.retry,
            "error": self.error,
            "status_code": self.status_code,
        }


def _build_canonical_envelope(event: dict[str, Any]) -> dict[str, Any]:
    """Build a full AssistX canonical event envelope from an outbox event.

    The outbox stores minimal fields. This function adds the required
    envelope fields that AssistX's POST /api/events endpoint expects.
    """
    payload = event.get("payload", {})
    # correlation_id is REQUIRED on every emitted envelope (contract enforcement,
    # LLD §2). A fallback must be stable across retries: random IDs create a new
    # TraceGroup every time an event is replayed after a transient failure.
    correlation_id = payload.get("correlation_id")
    try:
        correlation_id = str(uuid.UUID(str(correlation_id)))
    except (ValueError, AttributeError, TypeError):
        stable_event_key = str(event.get("event_id") or event.get("idempotency_key") or "")
        if not stable_event_key:
            raise ValueError("outbox event requires a stable event or idempotency ID")
        correlation_id = str(uuid.uuid5(
            uuid.NAMESPACE_URL, f"auto-router:assistx-event:{stable_event_key}"
        ))
    task_id = payload.get("task_id")
    route_id = payload.get("route_id")

    occurred_at = event.get("created_at")
    if type(occurred_at) in (int, float):
        occurred_at = datetime.fromtimestamp(occurred_at, tz=timezone.utc).isoformat()
    if not isinstance(occurred_at, str):
        raise ValueError("missing event occurrence")
    stamp = datetime.fromisoformat(occurred_at.replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("event occurrence requires timezone")

    subject: dict[str, str] = {"kind": "task", "id": task_id} if task_id else {"kind": "event", "id": event["event_id"]}

    # AssistX's canonical EventLink contract is a typed list, not a map.
    # Keep relationship names and target labels aligned with swarm_core.py.
    links: list[dict[str, str]] = []
    if task_id:
        links.append({"rel": "FOR_TASK", "target_type": "Task", "target_id": str(task_id)})
    if route_id:
        links.append({"rel": "FOR_ROUTE", "target_type": "RouteDecision", "target_id": str(route_id)})

    node_id = payload.get("node_id") or payload.get("provider_id") or payload.get("provider") or "unknown"

    return {
        "event_id": event["event_id"],
        "event_type": event["event_type"],
        "source_repo": "auto-router",
        "source_service": event.get("source_service", "auto-router"),
        "node_id": str(node_id),
        "occurred_at": occurred_at,
        "idempotency_key": event["idempotency_key"],
        "schema_version": SCHEMA_VERSION,
        "subject": subject,
        "payload": payload,
        "artifact_refs": [],
        "metadata": {},
        "privacy": {"pii": False, "privacy_class": "internal", "retention_class": "keep"},
        "correlation_id": correlation_id,
        "links": links,
    }


class AssistXEventDispatcher:
    """Posts pending outbox events to AssistX and updates event state.

    The dispatcher is intentionally explicit and operator-triggered for now.
    A background loop can be added later once the AssistX event sink is stable.
    """

    def __init__(
        self,
        outbox: EventOutbox,
        sink_url: str | None,
        timeout_seconds: float = 10.0,
        max_attempts: int = 5,
        basic_auth_user: str = "",
        basic_auth_pass: str = "",
        service_token: str = "",
    ):
        self.outbox = outbox
        self.sink_url = sink_url
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max_attempts
        self.service_token = service_token.strip()
        self.basic_auth = (
            (basic_auth_user, basic_auth_pass)
            if not self.service_token and basic_auth_user and basic_auth_pass
            else None
        )

    @property
    def configured(self) -> bool:
        return bool(self.sink_url)

    async def dispatch_pending(self, limit: int = 25, dry_run: bool = False) -> list[DispatchResult]:
        events = self.outbox.pending(limit=limit)
        if dry_run:
            return [
                DispatchResult(
                    event_id=event["event_id"],
                    status="dry_run",
                    delivered=False,
                    retry=False,
                    error=None,
                )
                for event in events
            ]
        if not self.sink_url:
            return [
                DispatchResult(
                    event_id=event["event_id"],
                    status="not_configured",
                    delivered=False,
                    retry=True,
                    error="AUTO_ROUTER_ASSISTX_EVENT_SINK_URL is not configured",
                )
                for event in events
            ]

        results: list[DispatchResult] = []
        # Validate the destination before taking any effect on the outbox.
        # A misconfigured scoped destination must not consume retry attempts.
        try:
            headers = (
                scoped_headers(str(self.sink_url), EVENT_PATH, self.service_token)
                if self.service_token
                else {}
            )
        except ValueError:
            return [
                DispatchResult(
                    event_id=event["event_id"],
                    status="configuration_hold",
                    delivered=False,
                    retry=True,
                    error="AssistX scoped transport configuration rejected",
                )
                for event in events
            ]
        async with httpx.AsyncClient(
            timeout=self.timeout_seconds,
            headers=headers,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            for event in events:
                result = await self._dispatch_one(client, event)
                results.append(result)
                if result.status_code in {401, 403}:
                    break
        return results

    async def _dispatch_one(self, client: httpx.AsyncClient, event: dict[str, Any]) -> DispatchResult:
        event_id = str(event["event_id"])
        try:
            envelope = _build_canonical_envelope(event)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
            error = "Invalid stored event envelope"
            self.outbox.mark_failed(event_id, error, retry=False)
            return DispatchResult(event_id=event_id, status="dead_letter", delivered=False, retry=False, error=error)
        try:
            headers = (
                {"X-AssistX-Internal-Token": self.service_token}
                if self.service_token
                else None
            )
            response = await client.post(
                str(self.sink_url),
                json=envelope,
                headers=headers,
                auth=None if self.service_token else self.basic_auth,
            )
        except Exception:
            # Transport exception details may contain sensitive sink URLs,
            # request contents, private headers or other untrusted text.
            # Persist only a constant reason, retaining retry/dead-letter state.
            # The same attempt cap the response path below applies.
            #
            # It used to be hardcoded `retry=True`, so a transport failure -- the
            # sink unreachable, a DNS failure, a timeout -- retried forever and
            # never reached dead_letter, while an event the sink actively rejects
            # was cleaned up after five. That is backwards: the failure most
            # likely to persist was the immortal one.
            #
            # `pending()` selects status IN ('pending','retry') oldest-first under
            # a LIMIT, so every immortal row holds a slot at the head of every
            # batch. Once they fill the limit, newly enqueued events are never
            # dispatched at all -- starvation that looks like a quiet outbox.
            retry = int(event.get("attempts") or 0) + 1 < self.max_attempts
            error = "AssistX event delivery transport failure"
            self.outbox.mark_failed(event_id, error, retry=retry)
            return DispatchResult(
                event_id=event_id,
                status="retry" if retry else "dead_letter",
                delivered=False,
                retry=retry,
                error=error,
            )

        if 200 <= response.status_code < 300:
            # HTTP success alone is not a canonical acceptance receipt.
            try:
                ack = response.json()
            except (ValueError, UnicodeError):
                ack = None
            if not isinstance(ack, dict) or ack.get("accepted") is not True or ack.get("event_id") != event_id:
                retry = int(event.get("attempts") or 0) + 1 < self.max_attempts
                error = "AssistX acceptance receipt missing or mismatched"
                self.outbox.mark_failed(event_id, error, retry=retry)
                return DispatchResult(event_id=event_id, status="retry" if retry else "dead_letter", delivered=False, retry=retry, error=error, status_code=response.status_code)
            self.outbox.mark_delivered(event_id)
            return DispatchResult(
                event_id=event_id,
                status="delivered",
                delivered=True,
                retry=False,
                status_code=response.status_code,
            )

        if response.status_code in {401, 403}:
            return DispatchResult(event_id=event_id, status="auth_hold", delivered=False, retry=True, error="AssistX authentication rejected", status_code=response.status_code)

        retry = response.status_code in {408, 425, 429, 500, 502, 503, 504}
        if int(event.get("attempts") or 0) + 1 >= self.max_attempts:
            retry = False
        # Do not persist or expose upstream-controlled response text in the
        # durable outbox last_error or returned DispatchResult.
        error = f"AssistX returned HTTP {response.status_code}"
        self.outbox.mark_failed(event_id, error, retry=retry)
        return DispatchResult(
            event_id=event_id,
            status="retry" if retry else "dead_letter",
            delivered=False,
            retry=retry,
            error=error,
            status_code=response.status_code,
        )