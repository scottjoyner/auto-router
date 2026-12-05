"""Build signed proposal handoffs; never authorize or execute a tool.

The caller must supply independently verified executor claims and a trusted
proposal validator. The returned material is private and must not be logged.
No network submission or live gateway installation is performed here.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class HandoffHold(RuntimeError):
    pass


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def identity(value: Any) -> bool:
    return (type(value) is str and 1 <= len(value) <= 300
            and all(33 <= ord(c) <= 126 for c in value))


@dataclass(frozen=True, slots=True)
class HandoffMaterial:
    proposal_json: bytes = field(repr=False)
    handoff_json: bytes = field(repr=False)
    signature: bytes = field(repr=False)
    response_bytes: bytes = field(repr=False)
    proposal_sha256: str

    @property
    def execution_authorized(self) -> bool:
        return False


def build_handoff(*, authority_id: str, producer_id: str, signer: Ed25519PrivateKey,
                  request_id: str, binding_sha256: str, executor_token: str,
                  payload: dict, response: dict,
                  verify_executor: Callable[[str], Mapping[str, Any]],
                  validate_proposal: Callable[[dict, dict], None],
                  ttl_ms: int = 30_000) -> HandoffMaterial:
    """Build one canonical, signed handoff after independent validation.

    The binding digest must come from the verified provider dispatch context,
    not caller metadata. The gateway still needs an authenticated sink and
    current-claim checks before publication. No signing key is loaded implicitly.
    The schema digest commits to the entire canonical function definition.
    """
    try:
        if (not all(identity(x) for x in (authority_id, producer_id, request_id))
                or not isinstance(signer, Ed25519PrivateKey)
                or type(binding_sha256) is not str
                or re.fullmatch(r"[0-9a-f]{64}", binding_sha256) is None
                or type(executor_token) is not str or not 1 <= len(executor_token) <= 16384
                or type(ttl_ms) is not int or not 1 <= ttl_ms <= 60_000):
            raise HandoffHold("invalid_handoff_configuration")
        # Snapshot mutable input before validation; never sign caller mutations.
        payload_bytes, response_bytes = canonical(payload), canonical(response)
        if not 0 < len(payload_bytes) <= 4 * 1024 * 1024 or not 0 < len(response_bytes) <= 2 * 1024 * 1024:
            raise HandoffHold("handoff_material_too_large")
        validated_payload = json.loads(payload_bytes)
        validated_response = json.loads(response_bytes)
        validate_proposal(validated_payload, validated_response)
        if canonical(validated_payload) != payload_bytes or canonical(validated_response) != response_bytes:
            raise HandoffHold("validator_mutated_material")
        claims = verify_executor(executor_token)
        fields = {k: claims.get(k) for k in ("task_id", "claim_id", "owner_issuer", "owner_subject")}
        generation, expiry = claims.get("projection_generation"), claims.get("exp")
        if (not all(identity(v) for v in fields.values()) or not identity(claims.get("agent_id"))
                or type(generation) is not int or not 1 <= generation < 2**63
                or type(expiry) is not int or not 0 < expiry < (2**63)//1000
                or not isinstance(claims.get("scopes"), list) or "inference" not in claims["scopes"]):
            raise HandoffHold("invalid_verified_claim")
        choices = validated_response["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise HandoffHold("invalid_tool_response")
        choice = choices[0]
        message = choice["message"]
        calls = message["tool_calls"]
        if (choice.get("finish_reason") != "tool_calls" or message.get("role") != "assistant"
                or message.get("function_call") is not None or not isinstance(calls, list)
                or len(calls) != 1):
            raise HandoffHold("invalid_tool_response")
        call = calls[0]
        fn = call["function"]
        name, call_id = fn["name"], call["id"]
        allowed = claims.get("allowed_tools")
        if (set(call) != {"id", "type", "function"} or call["type"] != "function"
                or set(fn) != {"name", "arguments"} or not identity(name) or not identity(call_id)
                or not isinstance(allowed, list) or not all(type(v) is str for v in allowed)
                or name not in allowed or type(fn["arguments"]) is not str
                or len(fn["arguments"].encode()) > 8192):
            raise HandoffHold("tool_scope_or_call_invalid")
        args = json.loads(fn["arguments"], object_pairs_hook=unique)
        if not isinstance(args, dict):
            raise HandoffHold("tool_arguments_not_object")
        argument_bytes = canonical(args)
        if len(argument_bytes) > 8192:
            raise HandoffHold("tool_arguments_too_large")
        definitions = [t for t in validated_payload["tools"]
                       if t.get("type") == "function" and t["function"]["name"] == name]
        if len(definitions) != 1:
            raise HandoffHold("tool_definition_missing_or_ambiguous")
        schema_hash = digest(canonical(definitions[0]))
        response_hash = digest(response_bytes)
        proposal_hash = digest(canonical(["assistx-tool-proposal-v1", request_id,
            fields["task_id"], fields["claim_id"], fields["owner_issuer"], fields["owner_subject"],
            generation, binding_sha256, response_hash, call_id, name, digest(argument_bytes), schema_hash]))
        proposal = dict(inference_request_id=request_id, **fields, projection_generation=generation,
                        binding_sha256=binding_sha256, response_sha256=response_hash,
                        tool_call_id=call_id, tool_name=name, arguments_json=argument_bytes.decode(),
                        schema_sha256=schema_hash)
        now = int(time.time() * 1000)
        until = min(now + ttl_ms, expiry * 1000)
        if until <= now:
            raise HandoffHold("executor_expired")
        token_hash = digest(executor_token.encode())
        handoff = dict(authority_id=authority_id, producer_id=producer_id,
                       proposal_sha256=proposal_hash, executor_sha256=token_hash,
                       issued_at_ms=now, expires_at_ms=until)
        signed = canonical(["assistx-tool-handoff-v1", authority_id, producer_id,
                            proposal_hash, token_hash, now, until])
        return HandoffMaterial(canonical(proposal), canonical(handoff), signer.sign(signed),
                               response_bytes, proposal_hash)
    except HandoffHold:
        raise
    except Exception:
        raise HandoffHold("handoff_material_not_verified") from None
