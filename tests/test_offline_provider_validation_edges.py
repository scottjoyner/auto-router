"""Hermetic edge-case coverage for offline provider config validation.

These tests exercise the pure validation helper in ``auto_router.offline_guard``
without touching the network, credentials, or the process environment: every
config is written to ``tmp_path`` and every variable lookup uses an explicit
``env`` mapping.
"""

from pathlib import Path

from auto_router.offline_guard import (
    strict_offline_enabled,
    validate_offline_provider_config,
)

_LOCAL_PROVIDER = """\
providers:
  - name: local
    type: lmstudio
    enabled: true
    base_url: http://127.0.0.1:1234/v1
    quota_class: local
"""


def _write(tmp_path: Path, content: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "providers.yaml"
    path.write_text(content, encoding="utf-8")
    return path


def test_missing_config_is_reported_with_path(tmp_path: Path) -> None:
    missing = tmp_path / "absent.yaml"

    errors = validate_offline_provider_config(missing, env={})

    assert errors == [f"provider config does not exist: {missing}"]


def test_providers_field_must_be_a_list(tmp_path: Path) -> None:
    path = _write(tmp_path, "providers: {name: local}\n")

    errors = validate_offline_provider_config(path, env={})

    assert errors == ["provider config field 'providers' must be a list"]


def test_non_object_provider_entries_are_reported(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """\
providers:
  - "not-a-mapping"
  - name: local
    type: lmstudio
    enabled: true
    base_url: http://127.0.0.1:1234/v1
    quota_class: local
""",
    )

    errors = validate_offline_provider_config(path, env={})

    assert "providers[0] must be an object" in errors
    # A valid enabled provider remains, so no "requires at least one" error.
    assert not any("at least one" in error for error in errors)


def test_unknown_type_and_gateway_managed_are_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """\
providers:
  - id: rogue
    type: ANTHROPIC
    enabled: true
    base_url: http://127.0.0.1:1234/v1
    quota_class: local
    gateway_managed: true
""",
    )

    errors = validate_offline_provider_config(path, env={})

    assert any("provider type 'anthropic' is not allowed offline" in error for error in errors)
    assert any("gateway_managed providers are forbidden" in error for error in errors)


def test_env_placeholders_expand_before_host_validation(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """\
providers:
  - name: templated
    type: lmstudio
    enabled: ${ROUTER_TEST_ENABLED:-true}
    base_url: ${ROUTER_TEST_URL:-http://127.0.0.1:1234/v1}
    quota_class: local
""",
    )

    assert validate_offline_provider_config(path, env={}) == []

    errors = validate_offline_provider_config(
        path,
        env={"ROUTER_TEST_URL": "https://api.example.com/v1"},
    )
    assert any("api.example.com" in error and "forbidden" in error for error in errors)

    allowed = validate_offline_provider_config(
        path,
        env={"ROUTER_TEST_URL": "http://xwing.example.ts.net:1234/v1"},
    )
    assert allowed == []


def test_access_urls_must_be_a_list(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        _LOCAL_PROVIDER + '    access_urls: "http://127.0.0.1:1234/v1"\n',
    )

    errors = validate_offline_provider_config(path, env={})

    assert any("access_urls must be a list" in error for error in errors)


def test_duplicate_access_urls_are_detected_after_normalization(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """\
providers:
  - name: local
    type: lmstudio
    enabled: true
    base_url: http://127.0.0.1:1234/v1
    access_urls:
      - http://192.168.1.20:1234/v1/
      - http://192.168.1.20:1234/v1
      - "   "
    quota_class: local
""",
    )

    errors = validate_offline_provider_config(path, env={})

    assert errors == ["local: duplicate access_urls entry 'http://192.168.1.20:1234/v1'"]


def test_malformed_base_url_and_non_integer_slots_are_reported(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """\
providers:
  - name: local
    type: lmstudio
    enabled: true
    base_url: ftp://127.0.0.1/v1
    parallel_slots: many
    quota_class: local
""",
    )

    errors = validate_offline_provider_config(path, env={})

    assert any("base_url must be a valid http(s) URL" in error for error in errors)
    assert any("parallel_slots must be an integer" in error for error in errors)


def test_non_positive_parallel_slots_do_not_require_runtime_identity(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        _LOCAL_PROVIDER + "    parallel_slots: 0\n",
    )

    assert validate_offline_provider_config(path, env={}) == []


def test_all_disabled_and_empty_registries_are_rejected(tmp_path: Path) -> None:
    all_disabled = _write(
        tmp_path / "disabled",
        """\
providers:
  - name: cloud
    type: openai_compatible
    enabled: false
    base_url: https://api.example.com/v1
    quota_class: brokered_free
""",
    )
    empty = _write(tmp_path / "empty", "providers: []\n")

    expected = ["strict offline mode requires at least one enabled local provider"]
    assert validate_offline_provider_config(all_disabled, env={}) == expected
    assert validate_offline_provider_config(empty, env={}) == expected


def test_strict_offline_flag_parsing_is_explicit() -> None:
    assert strict_offline_enabled({}) is True
    assert strict_offline_enabled({"AUTO_ROUTER_STRICT_OFFLINE": " yes "}) is True
    assert strict_offline_enabled({"AUTO_ROUTER_STRICT_OFFLINE": "OFF"}) is False
    assert strict_offline_enabled({"AUTO_ROUTER_STRICT_OFFLINE": ""}) is False
