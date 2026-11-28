"""The live-service skip is narrow: only a refused socket skips, not a bad service."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from tests.integration.test_health import _connection_refused, _get


class _ClientStub:
    base_url = "http://localhost:8000"

    def __init__(self, error: BaseException | httpx.Response):
        self.error = error
        self.headers: dict[str, str] | None = None

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        self.headers = kwargs.get("headers")
        if isinstance(self.error, BaseException):
            raise self.error
        return self.error


def test_health_request_skips_only_on_connection_refused() -> None:
    refused = httpx.ConnectError("connect failed")
    refused.__cause__ = ConnectionRefusedError(111, "Connection refused")
    with pytest.raises(pytest.skip.Exception, match="live service unavailable"):
        _get(_ClientStub(refused), "/health")  # type: ignore[arg-type]


def test_health_request_preserves_other_connection_failures() -> None:
    unreachable = httpx.ConnectError("connect failed")
    unreachable.__cause__ = OSError(101, "Network is unreachable")
    assert not _connection_refused(unreachable)
    with pytest.raises(httpx.ConnectError):
        _get(_ClientStub(unreachable), "/health")  # type: ignore[arg-type]


def test_health_request_preserves_real_service_assertions() -> None:
    broken = httpx.Response(status_code=500, json={"service": "other"})
    resp = _get(_ClientStub(broken), "/health")  # type: ignore[arg-type]
    assert resp.status_code == 500
    assert resp.json()["service"] == "other"


def test_health_request_forwards_headers_on_live_services() -> None:
    ok = httpx.Response(status_code=200, headers={"X-Correlation-ID": "test-cid"})
    client = _ClientStub(ok)
    resp = _get(client, "/health", headers={"X-Correlation-ID": "test-cid"})  # type: ignore[arg-type]
    assert resp.headers["X-Correlation-ID"] == "test-cid"
    assert client.headers == {"X-Correlation-ID": "test-cid"}
