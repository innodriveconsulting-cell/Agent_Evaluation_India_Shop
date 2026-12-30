# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/ids.py
"""Ids the backend makes: sessions, invocations, jobs, events.

Generated ids are ``<prefix>-<26 chars>``: a millisecond timestamp in base 32 then random
bits (ULID-like), so they sort by creation time. A caller may choose its own session id
(ADK behaviour) within the pattern ucp-mcp accepts in its session header.
"""

from __future__ import annotations

import re
import secrets
import time
from typing import Final

SESSION_ID_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
USER_ID_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_ALPHABET: Final = "0123456789abcdefghjkmnpqrstvwxyz"


def _ulid() -> str:
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    chars = []
    for _ in range(26):
        chars.append(_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def new_session_id() -> str:
    """A generated session id."""
    return f"ses-{_ulid()}"


def new_invocation_id() -> str:
    """A generated invocation id."""
    return f"inv-{_ulid()}"


def new_job_id() -> str:
    """A generated turn job id."""
    return f"job-{_ulid()}"


def event_id(session_id: str, seq: int) -> str:
    """``<session_id>:<seq>``, seq zero-padded to 6 digits so ids sort in emit order."""
    return f"{session_id}:{seq:06d}"
