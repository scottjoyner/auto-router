import os

import pytest

from auto_router.settings import validate_database_placement


def test_relative_sqlite_path_is_rejected_when_production_persistent_root_is_required(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="container writable layer"):
        validate_database_placement(
            "sqlite:///./data/router.sqlite3",
            expected_root="/data",
            required=True,
        )


def test_absolute_sqlite_path_under_persistent_root_is_accepted(tmp_path):
    assert validate_database_placement(
        "sqlite:////data/router.sqlite3",
        expected_root="/data",
        required=True,
    )["persistent"] is True


def test_in_memory_sqlite_requires_explicit_test_context():
    assert validate_database_placement(
        "sqlite:///:memory:",
        expected_root="/data",
        required=False,
        test_context=True,
    )["persistent"] is False


def test_guard_reports_resolution_and_persistence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    result = validate_database_placement(
        "sqlite:///./data/router.sqlite3",
        expected_root="/data",
        required=False,
    )

    assert result["configured_url"] == "sqlite:///./data/router.sqlite3"
    assert result["resolved_path"] == os.path.abspath("data/router.sqlite3")
    assert result["expected_persistent_root"] == "/data"
    assert result["persistent"] is False


def test_three_slash_relative_data_path_reproduces_and_rejects_container_bug(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="container writable layer"):
        validate_database_placement("sqlite:///data/router.sqlite3", expected_root="/data", required=True)


def test_guard_and_real_ledger_resolve_same_path(tmp_path, monkeypatch):
    from auto_router.ledger import UsageLedger
    from auto_router.event_outbox import EventOutbox
    monkeypatch.chdir(tmp_path)
    persistent = tmp_path / "persistent"
    persistent.mkdir()
    for url in ("sqlite:///data/router.sqlite3", "sqlite:///./data/router.sqlite3", "sqlite:////data/router.sqlite3", "sqlite:///" + str(persistent / "router.sqlite3")):
        report = validate_database_placement(url, expected_root=str(persistent), required=False)
        assert report["resolved_path"] == str(UsageLedger._path_from_url(None, url).resolve())
        assert report["resolved_path"] == str(EventOutbox._path_from_url(None, url).resolve())


def test_guard_rejects_symlink_escape_and_root_itself(tmp_path):
    root = tmp_path / "persistent"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)
    for path in (root / "escape" / "router.sqlite3", root):
        with pytest.raises(ValueError, match="container writable layer"):
            validate_database_placement("sqlite:///" + str(path), expected_root=str(root), required=True)


# Hermetic guard contract table. Every path is an injected, synthetic absolute
# string under a non-existent root, so os.path.realpath is an identity operation
# here: no filesystem writes, no DB, no network, no dependence on the host cwd.
_HERMETIC_ROOT = "/__placement_guard_test__/persistent"


@pytest.mark.parametrize(
    "url, resolved_path, persistent, supported",
    [
        # Four slashes = absolute path strictly below the persistent root.
        (
            "sqlite:////__placement_guard_test__/persistent/router.sqlite3",
            _HERMETIC_ROOT + "/router.sqlite3",
            True,
            True,
        ),
        # Sibling with a shared string prefix is NOT under the root (boundary).
        (
            "sqlite:////__placement_guard_test__/persistent-other/router.sqlite3",
            "/__placement_guard_test__/persistent-other/router.sqlite3",
            False,
            True,
        ),
        # The root directory itself is not a usable database path.
        ("sqlite:////__placement_guard_test__/persistent", _HERMETIC_ROOT, False, True),
        ("sqlite:///:memory:", ":memory:", False, True),
        # A non-SQLite URL is reported unsupported, never treated as persistent.
        ("postgresql://host/db", None, None, False),
    ],
)
def test_database_placement_contract_with_injected_paths(url, resolved_path, persistent, supported):
    report = validate_database_placement(url, expected_root=_HERMETIC_ROOT, required=False)
    assert report == {
        "configured_url": url,
        "resolved_path": resolved_path,
        "expected_persistent_root": _HERMETIC_ROOT,
        "persistent": persistent,
        "supported": supported,
    }


def test_required_rejects_non_persistent_but_test_context_is_explicit_escape_hatch():
    with pytest.raises(ValueError, match="container writable layer"):
        validate_database_placement("sqlite:///:memory:", expected_root=_HERMETIC_ROOT, required=True)

    report = validate_database_placement(
        "sqlite:///:memory:", expected_root=_HERMETIC_ROOT, required=True, test_context=True
    )
    assert report["persistent"] is False
    assert report["supported"] is True
