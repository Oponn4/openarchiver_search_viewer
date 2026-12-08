"""A bearer token for Claude sessions on the home server (apport-mcp): read mail, leave drafts.

The token maps to one user and may call only the routes in ALLOWED: search, reading mail and
attachments, the account list and the drafts inbox. Sending, the outbox, inbox actions and devices
stay closed, whatever the client asks for. It works only from home (devices.is_public), never through
the public host. Only the SHA-256 of the token is stored, in APPORT_STATE_DIR/agent-token.json.

    python agent_token.py new [user]   # prints a fresh token once, replaces the old one
    python agent_token.py off          # removes it
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from pathlib import Path

import users

ALLOWED: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (method, re.compile(pattern))
    for method, pattern in (
        ("GET", r"/api/search"),
        ("GET", r"/api/mail/[^/]+"),
        ("GET", r"/api/mail/[^/]+/attachments/[^/]+"),
        ("GET", r"/api/(inbox|sent|archive)"),
        ("GET", r"/api/(inbox|sent|archive)/[^/]+/message"),
        ("GET", r"/api/(inbox|sent|archive)/[^/]+/attachments/\d+"),
        ("GET", r"/api/compose/accounts"),
        ("GET", r"/api/drafts"),
        ("POST", r"/api/drafts"),
        ("POST", r"/api/compose/uploads"),  # files for a draft, not sending
    )
)


def _file() -> Path:
    return Path(os.environ.get("APPORT_STATE_DIR", "/data")) / "agent-token.json"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def user_for(token: str) -> str | None:
    """The user behind a token, or None when it does not match."""
    try:
        stored = json.loads(_file().read_text())
    except (OSError, ValueError):
        return None
    expected = str(stored.get("sha256", ""))
    if not expected or not token or not hmac.compare_digest(_digest(token), expected):
        return None
    return str(stored.get("user") or users.OWNER)


def allowed(method: str, path: str) -> bool:
    return any(method == allowed_method and pattern.fullmatch(path) for allowed_method, pattern in ALLOWED)


def _new(user: str) -> None:
    token = secrets.token_urlsafe(32)
    path = _file()
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"sha256": _digest(token), "user": user}))
    os.chmod(temporary, 0o600)
    temporary.replace(path)
    print(token)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "new":
        _new(sys.argv[2] if len(sys.argv) > 2 else users.OWNER)
    elif len(sys.argv) == 2 and sys.argv[1] == "off":
        _file().unlink(missing_ok=True)
        print("agent token removed", file=sys.stderr)
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
