"""Hermetic contract pins for ``fleet_task_dispatcher._validate_base_url``.

Pure in-memory test: ``_validate_base_url`` uses only ``urlsplit`` and the pure
``offline_guard.host_is_offline_allowed`` (stdlib ``ipaddress`` + env mapping).
No network, provider registry, SQLite DB or live service is touched, so this is
safe under the SWAP_RESERVE_LOW / IO_PRESSURE launch hold.

An existing test (``test_fleet_live_discovery_security.py``) already pins the
public-host rejection. These cases pin the three *other* fail-closed rules --
scheme/hostname validity and URL credentials -- plus the accepted offline host
shapes, so the validation contract is complete and fail-closed.
"""

from __future__ import annotations

import pytest

from auto_router import fleet_task_dispatcher as discovery


@pytest.fixture(autouse=True)
def _clean_offline_host_env(monkeypatch):
    """Do not let a live allow-list env var decide what 'public' means here."""
    monkeypatch.delenv("AUTO_ROUTER_OFFLINE_ALLOWED_HOSTS", raising=False)


@pytest.mark.parametrize(
    "base_url",
    [
        "http://node-a:1234/v1",            # single-label tailnet/service host
        "https://localhost:1234/v1",        # explicit loopback name
        "http://127.0.0.1:1234/v1",         # loopback IP
        "http://100.69.1.2:1234/v1",        # Tailscale CGNAT range (100.64/10)
        "http://node-a.local:1234/v1",      # .local suffix
    ],
)
def test_accepts_offline_base_url_shapes(base_url: str) -> None:
    discovery._validate_base_url(base_url, provider_name="local-provider")


@pytest.mark.parametrize(
    "base_url",
    [
        "",                                  # empty
        "not-a-url",                         # no scheme, no host
        "ftp://node-a:1234/v1",              # non-http(s) scheme
        "file:///tmp/models.json",           # file scheme
        "http:///v1",                        # http scheme but no hostname
    ],
)
def test_rejects_invalid_scheme_or_missing_host(base_url: str) -> None:
    with pytest.raises(discovery.DiscoveryConfigError, match="invalid LM Studio base_url"):
        discovery._validate_base_url(base_url, provider_name="local-provider")


@pytest.mark.parametrize(
    "base_url",
    [
        "http://user@node-a:1234/v1",
        "http://user:pass@node-a:1234/v1",
        "https://svc:secret@node-a.local:1234/v1",
    ],
)
def test_rejects_url_credentials(base_url: str) -> None:
    with pytest.raises(discovery.DiscoveryConfigError, match="api_token_env"):
        discovery._validate_base_url(base_url, provider_name="local-provider")


def test_rejects_public_host_even_with_userinfo() -> None:
    # Credentials are checked before the host allow-list; both are fail-closed.
    with pytest.raises(discovery.DiscoveryConfigError, match="api_token_env"):
        discovery._validate_base_url(
            "http://user:pass@api.openai.com/v1", provider_name="public-provider"
        )
    with pytest.raises(discovery.DiscoveryConfigError, match="public or unresolved"):
        discovery._validate_base_url("https://api.openai.com/v1", provider_name="public-provider")


def test_provider_name_is_echoed_in_error() -> None:
    with pytest.raises(discovery.DiscoveryConfigError, match="'my-provider'"):
        discovery._validate_base_url("ftp://node-a:1234/v1", provider_name="my-provider")
