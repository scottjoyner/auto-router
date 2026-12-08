from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .owner_binding import OwnerBindingError, assert_claim_owner, owner_binding_required


class ExecutorClaimFenceError(RuntimeError):
    pass


class ExecutorClaimFenceUnavailable(ExecutorClaimFenceError):
    """The independent AssistX authority could not be contacted or trusted."""


def _executor_metadata(request: Any) -> dict[str, Any] | None:
    metadata = request.metadata if isinstance(getattr(request, "metadata", None), dict) else {}
    # Caller-controlled model request metadata is not a trusted service
    # identity. Do not interpret an "authenticated" boolean as a lease fence:
    # upstream middleware must use a signed executor token instead.
    if "assistx_service" in metadata:
        raise ExecutorClaimFenceError("untrusted service identity cannot bypass claim fence")
    value = metadata.get("assistx_executor")
    if not isinstance(value, dict):
        raise ExecutorClaimFenceError("claim-scoped executor lineage is missing")
    return value


async def fetch_active_claim_status(
    identity: dict[str, Any], *, require_https: bool = False,
) -> dict[str, Any]:
    """Fetch current claim/owner state from AssistX over the private service channel.

    In strict owner mode HTTPS, a pinned CA file, no ambient proxy and no
    redirects are mandatory. This response, not caller metadata or the signed
    executor JWT alone, is the independent owner-principal source.
    """
    task_id = str(identity.get("task_id") or "").strip()
    claim_id = str(identity.get("claim_id") or "").strip()
    agent_id = str(identity.get("agent_id") or "").strip()
    generation = identity.get("projection_generation")
    if (not task_id or not claim_id or not agent_id or type(generation) is not int
            or generation <= 0):
        raise ExecutorClaimFenceError("executor claim identity is incomplete")

    base_url = os.getenv("AUTO_ROUTER_EXECUTOR_CLAIM_STATUS_URL", "").strip().rstrip("/")
    service_token = os.getenv("AUTO_ROUTER_ASSISTX_EXECUTOR_SERVICE_TOKEN", "").strip()
    if not base_url or not service_token:
        raise ExecutorClaimFenceUnavailable(
            "AssistX executor claim-status service is not configured"
        )
    parsed_url = urlsplit(base_url)
    if (not parsed_url.hostname or parsed_url.username or parsed_url.password
            or parsed_url.query or parsed_url.fragment):
        raise ExecutorClaimFenceUnavailable("AssistX claim-status URL is invalid")
    if require_https and parsed_url.scheme != "https":
        raise ExecutorClaimFenceUnavailable(
            "strict owner binding requires HTTPS claim-status transport"
        )
    if parsed_url.scheme not in {"http", "https"}:
        raise ExecutorClaimFenceUnavailable("AssistX claim-status transport is unsupported")

    ca_file = os.getenv("AUTO_ROUTER_EXECUTOR_CLAIM_CA_FILE", "").strip()
    verify: bool | str = True
    if require_https:
        if not ca_file or not os.path.isabs(ca_file) or not os.path.isfile(ca_file):
            raise ExecutorClaimFenceUnavailable(
                "strict owner binding requires a pinned AssistX CA file"
            )
        verify = ca_file
    elif ca_file:
        if not os.path.isabs(ca_file) or not os.path.isfile(ca_file):
            raise ExecutorClaimFenceUnavailable("AssistX claim-status CA file is invalid")
        verify = ca_file

    try:
        timeout = float(os.getenv("AUTO_ROUTER_EXECUTOR_CLAIM_TIMEOUT_SECONDS", "2"))
    except ValueError as exc:
        raise ExecutorClaimFenceUnavailable("AssistX claim-status timeout is invalid") from exc
    if not 0.2 <= timeout <= 5.0:
        raise ExecutorClaimFenceUnavailable(
            "AssistX claim-status timeout is outside the safe range"
        )
    url = f"{base_url}/api/executor/claims/{quote(task_id, safe='')}/status"
    try:
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, trust_env=False, verify=verify,
        ) as client:
            response = await client.get(
                url,
                headers={"Authorization": f"Bearer {service_token}"},
            )
    except httpx.HTTPError as exc:
        raise ExecutorClaimFenceUnavailable("AssistX claim-status check failed") from exc
    if response.status_code != 200:
        raise ExecutorClaimFenceUnavailable(
            f"AssistX claim-status check returned HTTP {response.status_code}"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise ExecutorClaimFenceUnavailable("AssistX claim-status response is not JSON") from exc
    if not isinstance(payload, dict):
        raise ExecutorClaimFenceUnavailable("AssistX claim-status response is invalid")
    if payload.get("active") is not True:
        raise ExecutorClaimFenceError(
            str(payload.get("reason") or "AssistX claim is not active")
        )
    actual = {
        "task_id": payload.get("task_id"),
        "claim_id": payload.get("claim_id"),
        "agent_id": payload.get("agent_id"),
        "projection_generation": payload.get("projection_generation"),
    }
    expected = {
        "task_id": task_id,
        "claim_id": claim_id,
        "agent_id": agent_id,
        "projection_generation": generation,
    }
    if actual != expected or type(actual["projection_generation"]) is not int:
        raise ExecutorClaimFenceError("AssistX active claim no longer matches executor token")
    lease_expiry = payload.get("lease_expires_at_ts")
    if type(lease_expiry) is not int or lease_expiry <= int(time.time() * 1000):
        raise ExecutorClaimFenceError("AssistX task lease expired before provider dispatch")
    try:
        assert_claim_owner(identity, payload)
    except OwnerBindingError as exc:
        raise ExecutorClaimFenceError(str(exc)) from exc
    return payload


async def assert_executor_claim_current(request: Any, state: Any) -> None:
    """Recheck AssistX authority after admission wait and before network dispatch."""
    identity = _executor_metadata(request)
    manager = getattr(state, "runtime_projection_manager", None)
    current = getattr(manager, "current", None)
    if current is None or not current.is_fresh():
        raise ExecutorClaimFenceError("runtime projection is absent or expired")
    expected_generation = int(identity.get("projection_generation") or 0)
    if expected_generation != int(current.generation):
        raise ExecutorClaimFenceError("executor claim runtime projection is stale")
    await fetch_active_claim_status(identity, require_https=owner_binding_required())
