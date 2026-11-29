"""Hermetic grading-rule pins for ``grade_tool_call_probe`` (R60).

Every observation below is an in-memory dict.  No tool is executed, no port is
bound, and no file, network, credential or router state is read.
"""

from auto_router.tool_call_reliability import grade_tool_call_probe


def test_dict_and_json_argument_forms_are_the_same_semantic_call() -> None:
    # A dict payload and a JSON-string payload with reordered keys are the same
    # call.  The grader must canonicalize across both forms and fail closed on
    # the duplicate rather than mislabelling either form as malformed.
    dict_form = {"name": "read_file", "arguments": {"path": "README.md", "flags": []}}
    json_form = {
        "name": "read_file",
        "arguments": '{ "flags" : [] , "path" : "README.md" }',
    }

    single = grade_tool_call_probe({
        "probe_id": "duplicate_semantic_call",
        "expected_tools": ["read_file"],
        "tool_calls": [dict_form],
    })
    assert single["passed"] is True
    assert single["failures"] == []
    assert single["tool_call_count"] == 1

    duplicate = grade_tool_call_probe({
        "probe_id": "duplicate_semantic_call",
        "expected_tools": ["read_file"],
        "tool_calls": [dict_form, json_form],
    })
    assert duplicate["passed"] is False
    assert duplicate["failures"] == ["duplicate_semantic_call"]
    assert duplicate["tool_call_count"] == 2


def test_ungradable_calls_fail_closed_and_collapse_to_one_failure() -> None:
    # Blank names, non-object arguments and empty argument strings are all
    # ungradable.  Each is rejected, non-dict entries are ignored for the count,
    # and repeated violations collapse to one deduplicated failure code.
    result = grade_tool_call_probe({
        "probe_id": "malformed_arguments",
        "tool_calls": [
            {"name": "  ", "arguments": "{}"},
            {"name": "read_file", "arguments": [1, 2]},
            {"name": "read_file", "arguments": ""},
            "not-a-call-object",
        ],
    })
    assert result["passed"] is False
    assert result["failures"] == ["malformed_arguments"]
    assert result["tool_call_count"] == 3
