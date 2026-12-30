# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/rawdata.py
"""How raw payload bodies are stored and read back (migration 0003).

A body of ``COMPRESS_MIN_BYTES`` or more is stored gzip-compressed (level 6, ``mtime=0``, so
the same body always gives the same stored text) and base64-encoded, with encoding
``gzip+base64``. Smaller bodies keep their own encoding. The reference and sha256 are those of
the original bytes, so a stored body can always be checked against them.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
from typing import Final

from agent_lc.common.schemas.events import RawPayload

COMPRESS_MIN_BYTES: Final = 1024
GZIP: Final = "gzip+base64"


def encode(payload: RawPayload) -> tuple[str, str, int]:
    """(encoding, stored body, original size in bytes) for a payload."""
    data = payload.to_bytes()
    if len(data) < COMPRESS_MIN_BYTES:
        return payload.encoding, payload.body, len(data)
    packed = gzip.compress(data, compresslevel=6, mtime=0)
    return GZIP, base64.b64encode(packed).decode("ascii"), len(data)


def read_raw(encoding: str, body: str) -> bytes:
    """The original bytes of a stored body, for any encoding."""
    if encoding == GZIP:
        return gzip.decompress(base64.b64decode(body, validate=True))
    if encoding == "base64":
        return base64.b64decode(body, validate=True)
    return body.encode("utf-8")


def verify(encoding: str, body: str, sha256: str) -> bool:
    """True when the stored body decodes to bytes with the recorded sha256."""
    return hashlib.sha256(read_raw(encoding, body)).hexdigest() == sha256
