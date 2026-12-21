"""Narrow AssistX service transport, matching server PR #796.

No new credentials, no token copying, and no operator-password fallback
when the provisioned scoped service credential is selected.
"""
from urllib.parse import urlsplit

PROJECTION_PATH = "/api/router/runtime-projection"
EVENT_PATH = "/api/events"


def scoped_headers(url: str, path: str, token: str) -> dict[str, str]:
    if path not in (PROJECTION_PATH, EVENT_PATH):
        raise ValueError("unsupported AssistX service scope")
    # The deployed private Compose origin is deliberately pinned; other
    # origins need separately reviewed configuration, not automatic forwarding.
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.netloc != "assistx-api:8000"
        or parsed.path != path
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("AssistX scoped service destination rejected")
    if (
        not token
        or len(token) > 4096
        or not token.isascii()
        or any(ord(c) < 33 or ord(c) > 126 for c in token)
    ):
        raise ValueError("AssistX scoped service credential invalid")
    return {"X-AssistX-Internal-Token": token}
