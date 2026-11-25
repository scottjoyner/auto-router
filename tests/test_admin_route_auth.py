from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auto_router.backlog_routes import register_backlog_routes
from auto_router.cli_routes import register_cli_routes
from auto_router.live_model_routes import register_live_model_routes
from auto_router.ops_dashboard_routes import register_ops_dashboard_routes

TOKEN = "test-admin-token-abcdef123456"

# Every /admin route that used to answer anonymously. These endpoints expose the
# fleet's provider inventory, tailscale-reachable node list and live-model
# registry, and the POSTs mutate the provider registry or enqueue backlog work.
GATED = [
    ("GET", "/admin/ops/summary"),
    ("GET", "/admin/ops/preflight"),
    ("GET", "/api/dashboard/ops-summary"),
    ("GET", "/admin/live-models"),
    ("POST", "/admin/live-models/refresh"),
    ("POST", "/admin/providers/probe"),
    ("GET", "/admin/agent-clis"),
    ("POST", "/admin/agent-clis/discover"),
    ("GET", "/admin/backlog/assistx/config"),
    ("POST", "/admin/backlog/dry-run"),
    ("POST", "/admin/backlog/burn-down"),
]

# Prometheus-style scrapers cannot present an admin token, so these must stay open.
UNGATED = [("GET", "/metrics/ops")]


@pytest.fixture
def client(monkeypatch):
    # Settings() loads the repo's .env, which carries the live production admin
    # token and wins over os.environ. Bind the dependency to a fixed token so the
    # test never depends on (or exercises) real credentials.
    monkeypatch.setattr(
        "auto_router.security.get_settings",
        lambda: SimpleNamespace(admin_token=TOKEN),
    )
    app = FastAPI()
    state = SimpleNamespace()
    register_ops_dashboard_routes(app, state)
    register_live_model_routes(app, state)
    register_cli_routes(app, state)
    register_backlog_routes(app, state)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.mark.parametrize("method,path", GATED)
def test_admin_route_rejects_anonymous(client, method, path):
    response = client.request(method, path)
    assert response.status_code == 401, f"{path} answered {response.status_code} anonymously"


@pytest.mark.parametrize("method,path", GATED)
def test_admin_route_rejects_wrong_token(client, method, path):
    response = client.request(method, path, headers={"X-Admin-Token": "not-the-token"})
    assert response.status_code == 401


@pytest.mark.parametrize("method,path", GATED)
def test_admin_route_accepts_admin_token(client, method, path):
    """Auth must be the only new gate -- a valid token has to get past 401 and
    reach the handler (a 500 here means the dependency passed and state was thin)."""
    response = client.request(method, path, headers={"X-Admin-Token": TOKEN})
    assert response.status_code != 401
    assert response.status_code != 403


@pytest.mark.parametrize("method,path", UNGATED)
def test_scrape_endpoint_stays_open(client, method, path):
    response = client.request(method, path)
    assert response.status_code != 401, f"{path} must remain scrapeable without a token"


def test_missing_token_config_fails_closed(client, monkeypatch):
    """If the token is unset the endpoints must lock down, not open up."""
    monkeypatch.setattr(
        "auto_router.security.get_settings",
        lambda: SimpleNamespace(admin_token=""),
    )
    response = client.get("/admin/ops/preflight")
    assert response.status_code == 401


def test_token_via_basic_auth(client):
    response = client.get("/admin/ops/preflight", auth=("admin", TOKEN))
    assert response.status_code != 401


def test_token_via_bearer(client):
    response = client.get("/admin/ops/preflight", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code != 401