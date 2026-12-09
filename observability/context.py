"""The current request id, carried through logs and events (Bit 13).

A contextvar is like a global variable, but each thread (and each asyncio
task) sees its own value, so concurrent requests never mix up their ids.
"""

import re
import uuid
from contextvars import ContextVar

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)

# Accept a caller's id only if it's short and boring: it ends up in our logs,
# and an attacker-controlled log line is an injection risk.
_VALID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def new_request_id(incoming: str | None = None) -> str:
    if incoming and _VALID.match(incoming):
        return incoming
    return uuid.uuid4().hex
