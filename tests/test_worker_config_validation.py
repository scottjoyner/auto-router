"""Hermetic tests for pure agent-worker configuration validation.

Only in-memory mappings/lists are used: no files, env vars, settings, providers,
clock or network. Inputs are checked for mutation as well.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from auto_router.worker_config_validation import validate_agent_worker_config


def _worker(**overrides: Any) -> dict[str, Any]:
    worker: dict[str, Any] = {
        "name": "hermes",
        "type": "hermes",
        "command": "hermes",
        "enabled": True,
        "priority": 10,
        "launcher": "hermes_oneshot",
        "env": {"LM_BASE_URL": "http://host.docker.internal:1234/v1"},
        "toolsets": ["terminal", "file"],
        "skills": ["skills"],
        "quota": {"dimension": "jobs_d", "mode": "manual_daily"},
        "policy": {
            "allowed_priorities": ["batch", "background"],
            "capabilities": ["code"],
            "allow_write_default": False,
        },
    }
    worker.update(overrides)
    return worker


def test_empty_config_and_minimal_valid_record() -> None:
    assert validate_agent_worker_config([]) == []
    assert validate_agent_worker_config({"agent_workers": []}) == []
    assert validate_agent_worker_config(
        {"name": "hermes", "type": "hermes", "command": "hermes"}
    ) == []
    assert validate_agent_worker_config([_worker(), _worker(name="codex")]) == []


def test_disabled_records_are_skipped_except_for_container_type() -> None:
    assert (
        validate_agent_worker_config([_worker(name="", type="", command="", enabled=False)]) == []
    )
    assert validate_agent_worker_config([{"enabled": "no", "name": "bad"}]) == []
    assert validate_agent_worker_config([42]) == ["agent_workers[0] must be an object"]


def test_missing_identity_fields_are_reported() -> None:
    errors = validate_agent_worker_config([{"name": "", "type": None, "command": "  "}])
    assert errors == [
        "agent_workers[0]: 'command' is required",
        "agent_workers[0]: 'name' is required",
        "agent_workers[0]: 'type' is required",
    ]


def test_duplicate_names_are_case_insensitive_and_reported_once() -> None:
    errors = validate_agent_worker_config(
        [_worker(name="Hermes"), _worker(name=" hermes "), _worker(name="hermes")]
    )
    assert errors == ["agent_workers: duplicate worker name 'hermes'"]


def test_unsupported_launcher_is_reported() -> None:
    errors = validate_agent_worker_config([_worker(launcher="magic")])
    assert errors == ["agent_workers[0].launcher is unsupported: 'magic'"]


def test_invalid_priorities_are_reported() -> None:
    for value in (-1, "10", True, 1.5):
        errors = validate_agent_worker_config([_worker(priority=value)])
        assert errors == ["agent_workers[0].priority must be a non-negative integer"]


def test_malformed_env_is_reported() -> None:
    errors = validate_agent_worker_config([_worker(env={"": "x", "BAD": {"nested": 1}})])
    assert errors == [
        "agent_workers[0].env has an empty variable name",
        "agent_workers[0].env.BAD must be a scalar value",
    ]
    assert validate_agent_worker_config([_worker(env=["NOPE"])]) == [
        "agent_workers[0].env must be an object"
    ]


def test_malformed_toolsets_and_skills_are_reported() -> None:
    errors = validate_agent_worker_config([_worker(toolsets="terminal", skills=[" ", 7])])
    assert errors == [
        "agent_workers[0].skills[0] must be a non-empty string",
        "agent_workers[0].skills[1] must be a non-empty string",
        "agent_workers[0].toolsets must be a list of non-empty strings",
    ]


def test_malformed_quota_is_reported() -> None:
    errors = validate_agent_worker_config([_worker(quota={"dimension": " ", "mode": 3})])
    assert errors == [
        "agent_workers[0].quota.dimension must be a non-empty string",
        "agent_workers[0].quota.mode must be a non-empty string",
    ]
    assert validate_agent_worker_config([_worker(quota=[])]) == [
        "agent_workers[0].quota must be an object"
    ]


def test_malformed_policy_is_reported() -> None:
    errors = validate_agent_worker_config(
        [
            _worker(
                policy={
                    "allowed_priorities": ["bogus"],
                    "capabilities": [None],
                    "allow_commit_default": "yes",
                }
            )
        ]
    )
    assert errors == [
        "agent_workers[0].policy.allow_commit_default must be a boolean",
        "agent_workers[0].policy.allowed_priorities[0] is not a known priority: 'bogus'",
        "agent_workers[0].policy.capabilities[0] must be a non-empty string",
    ]


def test_bad_top_level_shapes_never_raise() -> None:
    assert validate_agent_worker_config(None) == [
        "agent_workers config must be a mapping with an 'agent_workers' list or a list of records"
    ]
    assert validate_agent_worker_config("nope") == [
        "agent_workers config must be a mapping or a list of records"
    ]
    assert validate_agent_worker_config({"something": "else"}) == [
        "agent_workers config must contain an 'agent_workers' list"
    ]
    assert validate_agent_worker_config({"agent_workers": "nope"}) == [
        "agent_workers field 'agent_workers' must be a list"
    ]


def test_errors_are_order_independent_and_inputs_are_not_mutated() -> None:
    good = _worker()
    bad = _worker(name="", launcher="nope")
    original = deepcopy([good, bad])
    first = validate_agent_worker_config([good, bad])
    second = validate_agent_worker_config([bad, good])
    def normalize(errors: list[str]) -> list[str]:
        return sorted(re.sub(r"\[\d+\]", "[#]", error) for error in errors)

    assert normalize(first) == normalize(second)
    assert [good, bad] == original
