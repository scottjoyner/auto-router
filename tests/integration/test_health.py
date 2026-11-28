"""Basic integration health tests — all 3 services must be running."""

from __future__ import annotations

from typing import Any

import httpx
import pytest


def _connection_refused(exc: httpx.ConnectError) -> bool:
    """Only skip for a real refused socket, not for broken service behavior."""
    seen: set[int] = set()
    cause: BaseException | None = exc
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, ConnectionRefusedError):
            return True
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    return False


def _get(client: httpx.Client, path: str, **kwargs: Any) -> httpx.Response:
    try:
        return client.get(path, **kwargs)
    except httpx.ConnectError as exc:
        if _connection_refused(exc):
            pytest.skip(f"live service unavailable at {client.base_url} (connection refused)")
        raise


def test_assistx_health(assistx_client: httpx.Client) -> None:
    resp = _get(assistx_client, "/health")
    assert resp.is_success, f"AssistX health failed: {resp.status_code}"
    data = resp.json()
    assert data.get("service") in {"assistx", "auto-assist"}


def test_router_health(router_client: httpx.Client) -> None:
    resp = _get(router_client, "/health")
    assert resp.is_success, f"Router health failed: {resp.status_code}"
    data = resp.json()
    assert data.get("service") == "auto-router"


def test_router_api_health_alias(router_client: httpx.Client) -> None:
    resp = _get(router_client, "/api/health")
    assert resp.is_success, f"Router API health failed: {resp.status_code}"
    data = resp.json()
    assert data.get("service") == "auto-router"


def test_assign_health(assign_client: httpx.Client) -> None:
    resp = _get(assign_client, "/health")
    assert resp.is_success, f"Assign health failed: {resp.status_code}"
    data = resp.json()
    assert data.get("status") in ("ok", "degraded")


def test_correlation_id_propagation(assistx_client: httpx.Client) -> None:
    cid = "test-cid-integration"
    resp = _get(assistx_client, "/health", headers={"X-Correlation-ID": cid})
    assert resp.headers.get("X-Correlation-ID") == cid


def test_trace_id_propagation(assistx_client: httpx.Client) -> None:
    tid = "test-tid-integration"
    resp = _get(assistx_client, "/health", headers={"X-Trace-ID": tid})
    assert resp.headers.get("X-Trace-ID") == tid


def test_assistx_router_projection_surface(assistx_client: httpx.Client) -> None:
    resp = _get(assistx_client, "/api/router/context-projection")
    assert resp.is_success, f"Context projection failed: {resp.status_code}"

    projection = resp.json()
    metadata = projection.get("metadata", {})
    nodes = projection.get("nodes", [])

    assert projection.get("source") == "assistx"
    assert metadata.get("read_only") is True
    assert metadata.get("projection_version") == "router-context-v1"
    assert any(node.get("node_id") == "assistx-api" for node in nodes)

    backlog = _get(
        assistx_client,
        "/api/router/backlog-candidates?limit=5&queue=backlog&dry_run=true",
    )
    assert backlog.is_success, f"Backlog candidates failed: {backlog.status_code}"

    backlog_payload = backlog.json()
    assert backlog_payload.get("read_only") is True
    assert backlog_payload.get("dry_run") is True
    assert isinstance(backlog_payload.get("tasks"), list)
