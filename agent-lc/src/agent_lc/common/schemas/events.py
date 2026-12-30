# First copied on 2026-11-02 from harness/src/harness/schemas/events.py (commit 68cdd32); only
# the types agent-lc uses are kept. agent-lc owns this file.
"""Token usage and raw payloads.

Raw data rule: the raw provider (or tool) payload is stored *before* it is parsed; the event
that came from it carries the returned reference.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Annotated, Literal

from pydantic import Field

from agent_lc.common.schemas.messages import Frozen, NonEmptyStr

NonNegInt = Annotated[int, Field(ge=0)]


class TokenUsage(Frozen):
    """Token counts as the provider reported them. None means the provider gave no count.

    ``cached_input`` is part of ``input``; ``reasoning`` is part of ``output``.
    """

    input: NonNegInt | None = None
    cached_input: NonNegInt | None = None
    output: NonNegInt | None = None
    reasoning: NonNegInt | None = None


class RawPayload(Frozen):
    """A raw payload exactly as received, before any parsing.

    Attributes:
        source: Who sent it, for example a provider name or a tool name.
        content_type: Media type, for example ``"application/json"``.
        encoding: ``utf-8`` when body is the text itself, ``base64`` for binary bodies.
        body: The payload.
    """

    source: NonEmptyStr
    content_type: NonEmptyStr
    encoding: Literal["utf-8", "base64"] = "utf-8"
    body: str

    def to_bytes(self) -> bytes:
        """Return the payload bytes."""
        if self.encoding == "base64":
            return base64.b64decode(self.body, validate=True)
        return self.body.encode("utf-8")

    @property
    def sha256(self) -> str:
        """Hex sha256 of the payload bytes."""
        return hashlib.sha256(self.to_bytes()).hexdigest()
