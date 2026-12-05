"""Bounded router-observed completion attribution (not hardware attestation)."""
import re
import uuid

from .policy import mobile_artifact_matches


def _safe(value):
    return isinstance(value, str) and 1 <= len(value) <= 256 and all(32 <= ord(c) < 127 for c in value)


def mobile_execution_attribution(request, candidate, response, profile, latency_ms):
    metadata = request.metadata
    cid = metadata.get("assistx_mobile_request_id")
    handle = metadata.get("assistx_mobile_model_handle")
    # The consolidated router verifies signed mobile body scope before dispatch.
    # This check only narrows telemetry; it does not grant dispatch authority.
    if (profile != "mobile_exact_artifact" or request.stream
            or request.route != "chat_completions"
            or not isinstance(cid, str) or not re.fullmatch(r"kmr:[0-9a-f]{32}", cid)
            or not isinstance(handle, str) or not re.fullmatch(r"model:v1:[0-9a-f]{32}", handle)
            or not isinstance(metadata.get("assistx_executor"), dict)
            or not mobile_artifact_matches(request, candidate.model)
            or not 200 <= response.status_code < 300):
        return None
    # A gateway/broker response cannot establish direct runtime identity.
    provider = candidate.provider
    model = candidate.model
    if provider.gateway_managed or provider.type == "agentgateway" or response.provider != provider.name:
        return None
    if not isinstance(response.data, dict) or response.data.get("model") != model.provider_model or response.model != model.provider_model:
        return None
    fields = {"provider_id": provider.id, "node_id": provider.node_id,
              "runtime_instance_id": provider.runtime_instance_id,
              "model_instance_id": model.model_instance_id,
              "provider_model": model.provider_model,
              "artifact_fingerprint": model.artifact_fingerprint}
    if not all(_safe(value) for value in fields.values()):
        return None
    try:
        if str(uuid.UUID(request.request_id)) != request.request_id:
            return None
    except (ValueError, TypeError, AttributeError):
        return None
    if type(latency_ms) is not int or not 0 <= latency_ms <= 10_000_000_000:
        return None
    choices = response.data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return None
    choice = choices[0]
    message = choice.get("message")
    if (choice.get("finish_reason") not in ("stop","length") or not isinstance(message, dict)
            or message.get("role") != "assistant" or not isinstance(message.get("content"), str)
            or not message["content"].strip() or "tool_calls" in message or "function_call" in message):
        return None
    usage = response.data.get("usage")
    counts = None
    if isinstance(usage, dict):
        a,b = usage.get("prompt_tokens"),usage.get("completion_tokens")
        if (type(a) is int and type(b) is int and 0 <= a <= 1_000_000_000 and 0 <= b <= 1_000_000_000
                and ("total_tokens" not in usage or (type(usage["total_tokens"]) is int and usage["total_tokens"] == a+b))):
            counts = {"prompt_tokens":a,"completion_tokens":b,"total_tokens":a+b}
    return {"schema_version":1,"source":"router_observed_direct_completion",
            "mobile_request_id":cid,"router_request_id":request.request_id,
            "requested_model_handle":handle,**fields,"latency_ms":latency_ms,
            "usage":counts,"usage_source":"provider_reported" if counts is not None else None,
            "hardware_attested":False}
