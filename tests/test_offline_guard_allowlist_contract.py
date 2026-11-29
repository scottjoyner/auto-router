"""Hermetic contract tests for the strict-offline host guard.

Dated: 2026-11-29 (Slice 40 / integrated security review).

Every input here is injected explicitly through the ``env`` mapping. The two
pure predicates under test never read the process environment, a database, the
network, Docker, or the filesystem, so these tests pin the security-review
contract of ``auto_router.offline_guard`` without any external dependency. No
production code is changed.

The contract below is the operator escape hatch
``AUTO_ROUTER_OFFLINE_ALLOWED_HOSTS``: an otherwise-public host is admitted
only by its exact, normalized name (case-insensitive, whitespace-trimmed,
trailing-dot-stripped, brackets removed). It must never behave as a suffix,
prefix, or wildcard rule.
"""

from __future__ import annotations

import pytest

from auto_router.offline_guard import host_is_offline_allowed, strict_offline_enabled

# Mixed case, surrounding whitespace and a trailing dot must all normalize to
# the single admitted name; a second entry must stay independent.
_ALLOWED_ENV = {
    "AUTO_ROUTER_OFFLINE_ALLOWED_HOSTS": " API.Example.COM. , other.internal ",
}


def test_public_host_is_denied_without_an_injected_allowlist() -> None:
    assert host_is_offline_allowed("api.example.com", env={}) is False


@pytest.mark.parametrize(
    "host",
    ["api.example.com", "API.example.com.", " [api.example.com] ", "Other.Internal"],
)
def test_explicit_allowlist_admits_only_the_normalized_name(host: str) -> None:
    assert host_is_offline_allowed(host, env=_ALLOWED_ENV) is True


@pytest.mark.parametrize(
    "host",
    [
        "sub.api.example.com",  # a subdomain is not covered by the entry
        "api.example.com.evil.test",  # the entry is not a prefix match
        "example.com",  # a different name is not admitted
    ],
)
def test_explicit_allowlist_is_exact_not_a_wildcard(host: str) -> None:
    assert host_is_offline_allowed(host, env=_ALLOWED_ENV) is False


@pytest.mark.parametrize("allowlist", ["", " , , ", "   "])
def test_blank_allowlist_admits_no_public_host(allowlist: str) -> None:
    env = {"AUTO_ROUTER_OFFLINE_ALLOWED_HOSTS": allowlist}
    assert host_is_offline_allowed("api.example.com", env=env) is False


@pytest.mark.parametrize("host", ["   ", "[]", "."])
def test_empty_or_bracket_only_host_is_denied(host: str) -> None:
    assert host_is_offline_allowed(host, env=_ALLOWED_ENV) is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, True),  # missing key fails closed (strict offline stays ON)
        ("", False),
        ("true", True),
        (" ON ", True),
        ("yes", True),
        ("1", True),
        ("false", False),
        (" FALSE ", False),
        ("0", False),
    ],
)
def test_strict_offline_enabled_injected_values(value: str | None, expected: bool) -> None:
    env = {} if value is None else {"AUTO_ROUTER_STRICT_OFFLINE": value}
    assert strict_offline_enabled(env) is expected
