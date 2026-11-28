"""Offline recovery review adapter; never a runtime route or release authority."""
from .recovery_acceptance import evaluate_recovery_response


def review_recovery_response(*, trusted_kind, trusted_items, resource_hold, provider_payload):
    denied = {"accepted": False, "release_allowed": False, "reason": "INVALID_TRUSTED_CONTEXT"}
    if type(trusted_kind) is not str or trusted_kind not in ("damage", "pending"):
        return denied
    if resource_hold is not True or type(trusted_items) is not list or not trusted_items:
        return denied
    prefix = "D" if trusted_kind == "damage" else "S"
    if any(type(row) is not dict or type(row.get("id")) is not str or not row["id"].startswith(prefix) for row in trusted_items):
        return denied
    if type(provider_payload) is dict:
        choices = provider_payload.get("choices")
        if type(choices) is list and len(choices) == 1 and type(choices[0]) is dict:
            message = choices[0].get("message")
            if type(message) is dict:
                if any(key in message and message[key] is not None for key in ("tool_calls", "function_call")):
                    return dict(denied, reason="UNEXPECTED_TOOL_FIELD")
                content = message.get("content")
                if type(content) is str:
                    try:
                        if len(content.encode("utf-8")) > 16384:
                            return dict(denied, reason="INVALID_RESPONSE")
                    except UnicodeError:
                        return dict(denied, reason="INVALID_RESPONSE")
    return evaluate_recovery_response(trusted_kind, trusted_items, provider_payload, resource_hold)
