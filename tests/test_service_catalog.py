"""Hermetic tests for pure service-catalog parsing.

No network, settings, providers, databases or filesystem access is involved:
only plain dictionaries and in-memory pydantic models.
"""

from __future__ import annotations

from copy import deepcopy

from auto_router.context import ContextService, ServiceStatus
from auto_router.service_catalog import (
    DEFAULT_SERVICE_TYPE,
    merge_service_catalogs,
    normalize_service_id,
    parse_service_catalog,
    parse_service_record,
    parse_tags,
    service_catalog_index,
)


def test_normalize_service_id_collapses_separators_and_case() -> None:
    assert normalize_service_id("  Beelink_LFM  ") == "beelink-lfm"
    assert normalize_service_id("Web---API") == "web-api"
    assert normalize_service_id("--x__y z--") == "x-y-z"
    assert normalize_service_id(None) == ""
    assert normalize_service_id(42) == "42"


def test_parse_tags_accepts_lists_comma_strings_and_coerces_values() -> None:
    assert parse_tags(["fast", " local ", "fast"]) == {"fast", "local"}
    assert parse_tags("a, b ,,c") == {"a", "b", "c"}
    assert parse_tags(("x", 2)) == {"x", "2"}
    assert parse_tags(None) == set()
    assert parse_tags(123) == set()


def test_parse_service_record_normalizes_all_fields() -> None:
    record = {
        "id": "  Beelink_LFM  ",
        "name": "Beelink LFM",
        "url": " http://beelink:8000/v1 ",
        "health_url": "http://beelink:8000/health",
        "type": "rest",
        "status": "ONLINE",
        "priority": "5",
        "node_id": "beelink",
        "provider": "local",
        "tags": "fast, local",
        "description": " small local model ",
    }
    service = parse_service_record(record)
    assert service is not None
    assert service.service_id == "beelink-lfm"
    assert service.name == "Beelink LFM"
    assert service.url == "http://beelink:8000/v1"
    assert service.health_url == "http://beelink:8000/health"
    assert service.service_type == "api"
    assert service.status == ServiceStatus.online
    assert service.priority == 5
    assert service.node_id == "beelink"
    assert service.provider == "local"
    assert service.tags == {"fast", "local"}
    assert service.detail == "small local model"


def test_parse_service_record_uses_aliases_and_health_url_fallback() -> None:
    service = parse_service_record(
        {
            "service_id": "alpha",
            "probe_url": "http://alpha/health",
            "kind": "health-check",
            "state": "degraded",
        }
    )
    assert service is not None
    assert service.url == "http://alpha/health"
    assert service.health_url == "http://alpha/health"
    assert service.service_type == "health"
    assert service.status == ServiceStatus.degraded


def test_parse_service_record_falls_back_on_bad_and_missing_values() -> None:
    service = parse_service_record(
        {
            "id": "edge",
            "status": "not-a-status",
            "priority": "high",
            "type": "  ",
            "name": "   ",
        },
        default_priority=7,
    )
    assert service is not None
    assert service.status == ServiceStatus.unknown
    assert service.priority == 7
    assert service.service_type == DEFAULT_SERVICE_TYPE
    assert service.name == "edge"
    assert service.tags == set()


def test_parse_service_record_skips_invalid_and_disabled_records() -> None:
    assert parse_service_record("not a mapping") is None
    assert parse_service_record({"name": "   "}) is None
    assert parse_service_record({"id": "", "url": "http://x"}) is None
    assert parse_service_record({"id": "off", "enabled": False}) is None
    assert parse_service_record({"id": "off2", "disabled": "yes"}) is None
    assert parse_service_record({"id": "on", "enabled": "no"}) is None


def test_parse_service_record_truthy_flag_forms_keep_services() -> None:
    for flag in (True, 1, "TRUE", "yes", "on", "mystery"):
        service = parse_service_record({"id": f"svc-{flag}", "enabled": flag})
        assert service is not None
    service = parse_service_record({"id": "disabled-zero", "disabled": 0})
    assert service is not None


def test_parse_service_catalog_skips_junk_and_accepts_one_mapping() -> None:
    records = [None, "junk", 17, {"id": "only"}]
    catalog = parse_service_catalog(records)
    assert [service.service_id for service in catalog] == ["only"]
    assert [service.service_id for service in parse_service_catalog({"id": "single"})] == [
        "single"
    ]
    assert parse_service_catalog(None) == []
    assert parse_service_catalog(42) == []


def test_parse_service_catalog_dedups_last_wins_and_keeps_first_position() -> None:
    records = [
        {"id": "b", "priority": 50, "name": "first-b"},
        {"id": "a", "priority": 90},
        {"id": "b", "priority": 50, "name": "second-b"},
    ]
    catalog = parse_service_catalog(records)
    assert [service.service_id for service in catalog] == ["b", "a"]
    winning = next(service for service in catalog if service.service_id == "b")
    assert winning.name == "second-b"


def test_parse_service_catalog_sorts_by_priority_then_id_order_independently() -> None:
    records = [
        {"id": "zeta", "priority": 10},
        {"id": "alpha", "priority": 10},
        {"id": "beta", "priority": 1},
        {"id": "gamma"},
    ]
    catalog = parse_service_catalog(records)
    assert [service.service_id for service in catalog] == [
        "beta",
        "alpha",
        "zeta",
        "gamma",
    ]
    reversed_catalog = parse_service_catalog(list(reversed(records)))
    assert [service.service_id for service in reversed_catalog] == [
        service.service_id for service in catalog
    ]


def test_parse_service_catalog_never_mutates_input() -> None:
    records = [{"id": " X_Y ", "tags": ["a", "b"], "enabled": True}]
    before = deepcopy(records)
    parse_service_catalog(records)
    assert records == before


def test_service_catalog_index_uses_normalized_ids() -> None:
    services = parse_service_catalog([{"id": "Web API"}, {"id": "local", "priority": 2}])
    index = service_catalog_index(services)
    assert set(index) == {"web-api", "local"}
    assert index["web-api"].service_id == "web-api"


def test_merge_service_catalogs_later_groups_win_with_stable_order() -> None:
    base = parse_service_catalog(
        [{"id": "a", "priority": 20}, {"id": "b", "priority": 10}]
    )
    overlay = parse_service_catalog([{"id": "b", "priority": 10, "name": "overlay-b"}])
    merged = merge_service_catalogs(base, overlay, None)
    assert [service.service_id for service in merged] == ["b", "a"]
    winning = next(service for service in merged if service.service_id == "b")
    assert winning.name == "overlay-b"


def test_merge_service_catalogs_ignores_non_services_and_is_order_independent() -> None:
    first = parse_service_catalog([{"id": "a", "priority": 5}, {"id": "b", "priority": 5}])
    second = parse_service_catalog([{"id": "c", "priority": 5}])
    expected = ["a", "b", "c"]
    assert [s.service_id for s in merge_service_catalogs(first, second)] == expected
    assert [s.service_id for s in merge_service_catalogs(second, first)] == expected

    hand_built = ContextService(service_id="d", name="d", url="", priority=5)
    merged = merge_service_catalogs(first, ["not-a-service", hand_built])
    assert "d" in [service.service_id for service in merged]
