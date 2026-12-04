"""Deployment-approved, non-executing function-call proposal validation."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

from .attempt_broker import _unique_object

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
MAX_TOOLS = 16
MAX_SCHEMA_BYTES = 32768
MAX_ARGUMENT_BYTES = 8192


class ToolProposalError(ValueError):
    pass


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


def _bounded_tree(value: Any, depth: int = 0) -> None:
    if depth > 32:
        raise ToolProposalError("tool_json_depth_exceeded")
    if isinstance(value, dict):
        for key, item in value.items():
            # No remote or recursive schema references, even in nested schemas.
            if key in {"$ref", "$dynamicRef", "$recursiveRef", "$id", "$schema"}:
                raise ToolProposalError("tool_reference_not_supported")
            _bounded_tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _bounded_tree(item, depth + 1)


def _definition(tool: Any) -> tuple[str, str]:
    if not isinstance(tool, dict) or set(tool) != {"type", "function"} or tool["type"] != "function":
        raise ToolProposalError("unsupported_tool_definition")
    fn = tool["function"]
    if not isinstance(fn, dict) or set(fn) - {"name", "description", "parameters", "strict"}:
        raise ToolProposalError("unsupported_tool_definition")
    name, schema = fn.get("name"), fn.get("parameters")
    if (type(name) is not str or not _NAME.fullmatch(name)
            or not isinstance(schema, dict) or schema.get("type") != "object"
            or ("strict" in fn and type(fn["strict"]) is not bool)
            or ("description" in fn and type(fn["description"]) is not str)):
        raise ToolProposalError("invalid_tool_definition")
    _bounded_tree(schema)
    encoded = _canonical(tool)
    if len(encoded.encode()) > MAX_SCHEMA_BYTES:
        raise ToolProposalError("tool_definition_too_large")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise ToolProposalError("invalid_tool_schema") from None
    return name, encoded


@dataclass(frozen=True, slots=True)
class ToolProposalPolicy:
    """Immutable trusted registry. It does not authorize tools for a claim."""

    definitions: tuple[tuple[str, str], ...]

    @classmethod
    def from_definitions(cls, tools: list[dict]) -> ToolProposalPolicy:
        if not 1 <= len(tools) <= MAX_TOOLS:
            raise ToolProposalError("invalid_tool_count")
        entries = tuple(_definition(tool) for tool in tools)
        if len(dict(entries)) != len(entries):
            raise ToolProposalError("duplicate_tool_definition")
        return cls(entries)

    def requested(self, payload: dict) -> tuple[str, ...]:
        tools = payload.get("tools")
        if not isinstance(tools, list) or not 1 <= len(tools) <= MAX_TOOLS:
            raise ToolProposalError("invalid_tool_count")
        entries = tuple(_definition(tool) for tool in tools)
        approved = dict(self.definitions)
        if len(dict(entries)) != len(entries) or any(approved.get(n) != v for n, v in entries):
            raise ToolProposalError("tool_definition_not_approved")
        if (payload.get("parallel_tool_calls", False) is not False
                or type(payload.get("n", 1)) is not int or payload.get("n", 1) != 1):
            raise ToolProposalError("parallel_tool_proposals_not_supported")
        names = tuple(n for n, _ in entries)
        choice = payload.get("tool_choice", "auto")
        if isinstance(choice, dict):
            fn = choice.get("function")
            if (set(choice) != {"type", "function"} or choice.get("type") != "function"
                    or not isinstance(fn, dict) or set(fn) != {"name"}
                    or fn.get("name") not in names):
                raise ToolProposalError("tool_choice_not_approved")
        elif choice not in ("auto", "none", "required"):
            raise ToolProposalError("unsupported_tool_choice")
        return names

    def validate_response(self, payload: dict, response: dict, names: tuple[str, ...]) -> None:
        choices = response.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise ToolProposalError("invalid_tool_choice_count")
        choice = choices[0]
        if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
            raise ToolProposalError("invalid_tool_message")
        message = choice["message"]
        calls = message.get("tool_calls")
        selected = payload.get("tool_choice", "auto")
        if message.get("function_call") is not None or choice.get("finish_reason") == "function_call":
            raise ToolProposalError("legacy_function_call_not_supported")
        if calls is None or calls == []:
            if (choice.get("finish_reason") == "tool_calls" or selected == "required"
                    or isinstance(selected, dict)):
                raise ToolProposalError("required_tool_proposal_missing")
            return
        if (selected == "none" or not isinstance(calls, list) or len(calls) != 1
                or choice.get("finish_reason") != "tool_calls" or message.get("role") != "assistant"):
            raise ToolProposalError("invalid_tool_proposal")
        call = calls[0]
        if (not isinstance(call, dict) or set(call) != {"id", "type", "function"}
                or type(call.get("id")) is not str or not _ID.fullmatch(call["id"])
                or call.get("type") != "function" or not isinstance(call.get("function"), dict)):
            raise ToolProposalError("invalid_tool_proposal")
        fn = call["function"]
        name, raw = fn.get("name"), fn.get("arguments")
        if (set(fn) != {"name", "arguments"} or type(name) is not str or name not in names
                or (isinstance(selected, dict) and name != selected["function"]["name"])
                or type(raw) is not str or len(raw.encode()) > MAX_ARGUMENT_BYTES):
            raise ToolProposalError("tool_proposal_not_approved")
        try:
            args = json.loads(raw, object_pairs_hook=_unique_object,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if not isinstance(args, dict):
                raise ToolProposalError("tool_arguments_not_object")
            _bounded_tree(args)
            _canonical(args)  # Reject non-finite numbers, including exponent overflow.
            schema = json.loads(dict(self.definitions)[name])["function"]["parameters"]
            Draft202012Validator(schema).validate(args)
        except (ValueError, RecursionError, ValidationError):
            raise ToolProposalError("invalid_tool_arguments") from None


def reject_unsolicited_tools(response: dict) -> None:
    for choice in response["choices"]:
        if not isinstance(choice, dict):
            raise ToolProposalError("invalid_choice")
        message = choice.get("message")
        if (not isinstance(message, dict) or message.get("tool_calls") not in (None, [])
                or message.get("function_call") is not None
                or choice.get("finish_reason") in ("tool_calls", "function_call")):
            raise ToolProposalError("unsolicited_tool_proposal")
