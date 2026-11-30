"""Hermetic pins for the fail-closed branches of offline provider config validation.

No network, service, database or live-fleet access: every case is a tiny YAML
string written to pytest's tmp_path and validated entirely in memory.
"""

from pathlib import Path

from auto_router.offline_guard import validate_offline_provider_config


def _write(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "providers.yaml"
    path.write_text(content, encoding="utf-8")
    return path


def _valid_local_provider(*, extra: str = "", access_urls: str = "") -> str:
    urls = f"\n    access_urls:\n{access_urls}" if access_urls else ""
    return f"""
providers:
  - id: local-one
    type: lmstudio
    enabled: true
    base_url: http://127.0.0.1:1234/v1
    quota_class: local{urls}{extra}
"""


def test_rejects_unknown_provider_type(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
providers:
  - id: mystery
    type: mystery_runtime
    enabled: true
    base_url: http://127.0.0.1:1234/v1
    quota_class: local
""",
    )

    errors = validate_offline_provider_config(path, env={})

    assert any("provider type 'mystery_runtime' is not allowed offline" in e for e in errors)


def test_rejects_gateway_managed_even_when_otherwise_local(tmp_path: Path) -> None:
    path = _write(tmp_path, _valid_local_provider(extra="\n    gateway_managed: true"))

    errors = validate_offline_provider_config(path, env={})

    assert any("gateway_managed providers are forbidden" in e for e in errors)


def test_rejects_duplicate_access_urls_after_normalization(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        _valid_local_provider(
            access_urls="      - http://192.168.1.20:1234/v1\n      - http://192.168.1.20:1234/v1/\n"
        ),
    )

    errors = validate_offline_provider_config(path, env={})

    assert any("duplicate access_urls entry" in e for e in errors)


def test_rejects_non_list_access_urls(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
providers:
  - id: local-one
    type: lmstudio
    enabled: true
    base_url: http://127.0.0.1:1234/v1
    quota_class: local
    access_urls: http://192.168.1.20:1234/v1
""",
    )

    errors = validate_offline_provider_config(path, env={})

    assert any("access_urls must be a list" in e for e in errors)


def test_rejects_non_integer_parallel_slots(tmp_path: Path) -> None:
    path = _write(tmp_path, _valid_local_provider(extra="\n    parallel_slots: many"))

    errors = validate_offline_provider_config(path, env={})

    assert any("parallel_slots must be an integer" in e for e in errors)


def test_rejects_non_http_url_scheme(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
providers:
  - id: local-one
    type: lmstudio
    enabled: true
    base_url: ftp://127.0.0.1:1234/v1
    quota_class: local
""",
    )

    errors = validate_offline_provider_config(path, env={})

    assert any("base_url must be a valid http(s) URL" in e for e in errors)


def test_requires_at_least_one_enabled_provider(tmp_path: Path) -> None:
    path = _write(tmp_path, "providers: []\n")

    errors = validate_offline_provider_config(path, env={})

    assert errors == ["strict offline mode requires at least one enabled local provider"]


def test_rejects_non_list_providers(tmp_path: Path) -> None:
    path = _write(tmp_path, "providers:\n  id: local-one\n  type: lmstudio\n")

    errors = validate_offline_provider_config(path, env={})

    assert errors == ["provider config field 'providers' must be a list"]


def test_missing_config_file_fails_closed(tmp_path: Path) -> None:
    errors = validate_offline_provider_config(tmp_path / "absent.yaml", env={})

    assert errors and "provider config does not exist" in errors[0]


def test_env_expansion_cannot_smuggle_public_host(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        """
providers:
  - id: local-one
    type: lmstudio
    enabled: true
    base_url: ${PROVIDER_BASE:-http://127.0.0.1:1234/v1}
    quota_class: local
""",
    )

    assert validate_offline_provider_config(path, env={}) == []
    errors = validate_offline_provider_config(
        path, env={"PROVIDER_BASE": "https://public.example/v1"}
    )
    assert any("public.example" in e and "forbidden" in e for e in errors)
