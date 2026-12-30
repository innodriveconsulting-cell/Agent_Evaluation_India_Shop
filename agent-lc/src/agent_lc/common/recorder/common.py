# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# harness/src/harness/recorder/common.py
"""Shared recorder helpers: raw references and secret redaction."""

from __future__ import annotations

import re
from typing import Final

from agent_lc.common.schemas.events import RawPayload

_SECRET_URL: Final = re.compile(r"(postgres(?:ql)?://[^:/@\s]+:)[^@\s]+@")
_BEARER: Final = re.compile(r"(?i)(bearer\s+|api[_-]?key[\"'=:\s]+)[A-Za-z0-9._\-]{8,}")


def raw_ref(session_id: str, payload: RawPayload) -> str:
    """Content-addressed reference for a raw payload within a session."""
    return f"raw:{session_id}:{payload.sha256}"


def redact(text: str) -> str:
    """Remove passwords in connection strings and bearer tokens or API keys from text."""
    return _BEARER.sub(r"\1<redacted>", _SECRET_URL.sub(r"\1<redacted>@", text))
