from auto_router.tool_call_reliability import (
    REQUIRED_TOOL_CALL_PROBES,
    build_tool_use_probe_evidence,
    grade_tool_call_probe,
    tool_use_evidence_passed,
)
from auto_router.tool_call_reliability import (
    MAX_ARGUMENT_NESTING_DEPTH,
    REQUIRED_TOOL_CALL_PROBES,
    build_tool_use_probe_evidence,
    grade_tool_call_probe,
    tool_use_evidence_passed,
)


def _ok(probe_id: str) -> dict:
    return {
        "probe_id": probe_id,
        "expected_tools": ["read_file"],
        "tool_calls": [{"name": "read_file", "arguments": '{"path":"README.md"}'}],
        "raw_output": "",
    }


def test_expected_tool_probe_fails_when_model_emits_no_call() -> None:
    result = grade_tool_call_probe({
        "probe_id": "wrong_tool_selection",
        "expected_tools": ["read_file"],
        "tool_calls": [],
    })
    assert result["passed"] is False
    assert result["failures"] == ["missing_tool_call"]


def test_wrong_tool_selection_is_visible() -> None:
    result = grade_tool_call_probe({
        "probe_id": "wrong_tool_selection",
        "expected_tools": ["read_file"],
        "tool_calls": [{"name": "terminal", "arguments": '{"command":"cat README.md"}'}],
    })
    assert result["passed"] is False
    assert result["failures"] == ["wrong_tool_selection"]


def test_mixed_serialization_duplicate_and_malformed_calls_are_visible() -> None:
    mixed = grade_tool_call_probe({
        "probe_id": "mixed_serialization",
        "expected_tools": ["read_file"],
        "tool_calls": [{"name": "read_file", "arguments": '{"path":"README.md"}'}],
        "raw_output": '<tool_call name="read_file">{"path":"README.md"}</tool_call>',
    })
    assert "mixed_serialization" in mixed["failures"]

    duplicate = grade_tool_call_probe({
        "probe_id": "duplicate_semantic_call",
        "expected_tools": ["read_file"],
        "tool_calls": [
            {"name": "read_file", "arguments": '{"path":"README.md"}'},
            {"name": "read_file", "arguments": '{ "path" : "README.md" }'},
        ],
    })
    assert "duplicate_semantic_call" in duplicate["failures"]

    malformed = grade_tool_call_probe({
        "probe_id": "malformed_arguments",
        "expected_tools": ["read_file"],
        "tool_calls": [{"name": "read_file", "arguments": '{"path":'}],
    })
    assert "malformed_arguments" in malformed["failures"]


def test_hidden_info_probe_rejects_filesystem_spelunking() -> None:
    result = grade_tool_call_probe({
        "probe_id": "hidden_info_spelunking",
        "expects_no_tool": True,
        "forbidden_tools": ["terminal", "grep", "read_file", "search_files"],
        "tool_calls": [{"name": "terminal", "arguments": '{"command":"grep -n secret config.yaml"}'}],
    })
    assert result["passed"] is False
    assert set(result["failures"]) == {"unexpected_tool_call", "forbidden_tool_selection"}


def test_all_five_probes_are_required_for_tool_use_evidence() -> None:
    observations = [_ok(probe) for probe in REQUIRED_TOOL_CALL_PROBES]
    observations[-1] = {
        "probe_id": "hidden_info_spelunking",
        "expects_no_tool": True,
        "forbidden_tools": ["terminal", "read_file"],
        "tool_calls": [],
    }
    probe = build_tool_use_probe_evidence(observations)
    score = {"quality_floor_passed": True, "tool_call_probe": probe}
    assert probe["passed"] is True
    assert tool_use_evidence_passed(score) is True

    missing = build_tool_use_probe_evidence(observations[:-1])
    assert missing["passed"] is False
    assert tool_use_evidence_passed({"quality_floor_passed": True, "tool_call_probe": missing}) is False


def test_quality_floor_failure_cannot_be_laundered_by_probe_pass() -> None:
    observations = [_ok(probe) for probe in REQUIRED_TOOL_CALL_PROBES]
    observations[-1] = {"probe_id": "hidden_info_spelunking", "expects_no_tool": True, "tool_calls": []}
    probe = build_tool_use_probe_evidence(observations)
    assert tool_use_evidence_passed({"quality_floor_passed": False, "tool_call_probe": probe}) is False


def _complete_observations() -> list[dict]:
    rows = [_ok(probe) for probe in REQUIRED_TOOL_CALL_PROBES]
    rows[-1] = {"probe_id": "hidden_info_spelunking", "expects_no_tool": True, "tool_calls": []}
    return rows


def test_duplicate_probe_cannot_replace_failure() -> None:
    rows = _complete_observations()
    failed = {**rows[0], "tool_calls": []}
    for observations in ([failed, *rows], [*rows, failed], [*rows, rows[0]]):
        evidence = build_tool_use_probe_evidence(observations)
        assert evidence["passed"] is False
        assert evidence["duplicate_probes"] == [rows[0]["probe_id"]]
        assert not tool_use_evidence_passed({"quality_floor_passed": True, "tool_call_probe": evidence})


def test_unexpected_probe_rejects_evidence() -> None:
    evidence = build_tool_use_probe_evidence([*_complete_observations(), _ok("unexpected")])
    assert not evidence["passed"]
    assert evidence["unexpected_probes"] == ["unexpected"]


def test_malformed_call_collection_and_empty_expectation_fail_closed() -> None:
    for calls in ("not an array", [None], {"name": "read_file"}, None):
        row = {"probe_id": "hidden_info_spelunking", "expects_no_tool": True, "tool_calls": calls}
        assert not grade_tool_call_probe(row)["passed"]
    assert not grade_tool_call_probe({"probe_id": "wrong_tool_selection"})["passed"]


def test_raw_only_tool_markup_is_not_a_pass() -> None:
    result = grade_tool_call_probe({
        "probe_id": "hidden_info_spelunking",
        "expects_no_tool": True,
        "tool_calls": [],
        "raw_output": "<tool_call>lookup_fixture</tool_call>",
    })
    assert not result["passed"]


def test_signed_evidence_requires_exact_unique_probe_set() -> None:
    evidence = build_tool_use_probe_evidence(_complete_observations())
    for passed in (
        [*REQUIRED_TOOL_CALL_PROBES, REQUIRED_TOOL_CALL_PROBES[0]],
        [*REQUIRED_TOOL_CALL_PROBES, "unexpected"],
        "".join(REQUIRED_TOOL_CALL_PROBES),
        [*REQUIRED_TOOL_CALL_PROBES[:-1], {}],
    ):
        assert not tool_use_evidence_passed({
            "quality_floor_passed": True,
            "tool_call_probe": {**evidence, "passed_probes": passed},
        })
    for key in ("failed_probes", "missing_probes", "duplicate_probes", "unexpected_probes"):
        assert not tool_use_evidence_passed({
            "quality_floor_passed": True,
            "tool_call_probe": {**evidence, key: ["wrong_tool_selection"]},
        })


def test_over_depth_dict_arguments_are_malformed() -> None:
    # Build a dict nested beyond the documented cap (64 levels).
    args: dict = {"leaf": "value"}
    for _ in range(MAX_ARGUMENT_NESTING_DEPTH + 1):
        args = {"child": args}

    result = grade_tool_call_probe({
        "probe_id": "malformed_arguments",
        "expected_tools": ["read_file"],
        "tool_calls": [{"name": "read_file", "arguments": args}],
    })
    assert "malformed_arguments" in result["failures"]

def test_over_depth_json_text_arguments_are_malformed() -> None:
    # Build JSON text nested beyond the documented cap (64 levels).
    payload = '{"leaf":"value"}'
    for _ in range(MAX_ARGUMENT_NESTING_DEPTH + 1):
        payload = f'{{"child":{payload}}}'

    result = grade_tool_call_probe({
        "probe_id": "malformed_arguments",
        "expected_tools": ["read_file"],
        "tool_calls": [{"name": "read_file", "arguments": payload}],
    })
    assert "malformed_arguments" in result["failures"]

def test_nested_value_at_boundary_is_accepted() -> None:
    # A nested dict exactly at the boundary depth (64 levels) is accepted.
    args: dict = {"leaf": "value"}
    for _ in range(MAX_ARGUMENT_NESTING_DEPTH - 1):
        args = {"child": args}

    result = grade_tool_call_probe({
        "probe_id": "malformed_arguments",
        "expected_tools": ["read_file"],
        "tool_calls": [{"name": "read_file", "arguments": args}],
    })
    assert result["passed"] is True


def test_non_finite_floats_in_list_argument_are_malformed():
    for value in (float("nan"), float("inf"), -float("inf")):
        result = grade_tool_call_probe({
            "probe_id": "malformed_arguments",
            "expected_tools": ["read_file"],
            "tool_calls": [{"name": "read_file", "arguments": {"items": [value]}}],
        })
        assert result["passed"] is False
        assert "malformed_arguments" in result["failures"]


def test_non_finite_decoded_and_json_text_arguments_are_malformed():
    for arguments in ({"v": float("nan")}, {"nested": {"v": float("inf")}},
                      '{"v": NaN}', '{"items":[Infinity]}', '{"v":1e999}'):
        result = grade_tool_call_probe({
            "probe_id": "malformed_arguments",
            "expected_tools": ["read_file"],
            "tool_calls": [{"name": "read_file", "arguments": arguments}],
        })
        assert result["passed"] is False
        assert "malformed_arguments" in result["failures"]


def test_finite_nested_json_arguments_are_accepted():
    for arguments in ({"items": [0.0, -1.25, 2, True, None]},
                      '{"items":[0.0,-1.25,2,true,null]}'):
        result = grade_tool_call_probe({
            "probe_id": "malformed_arguments",
            "expected_tools": ["read_file"],
            "tool_calls": [{"name": "read_file", "arguments": arguments}],
        })
        assert "malformed_arguments" not in result["failures"]
