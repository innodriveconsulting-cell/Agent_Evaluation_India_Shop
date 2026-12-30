"""Opaque, deterministic pagination cursors.

A cursor encodes the next offset, a hash of the request it belongs to (without pagination)
and the index hash, so a cursor cannot be replayed against another query or another index.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from typing import Any

from ..canonical import dumps, sha256_json
from ..errors import InvalidParamsError


def request_key(catalog: Mapping[str, Any]) -> str:
    """Short hash of the search request without its pagination block."""
    return sha256_json({k: v for k, v in catalog.items() if k != "pagination"})[:16]


def encode(offset: int, request: str, index_hash: str) -> str:
    """Cursor for the page starting at offset."""
    payload = dumps({"i": index_hash[:16], "o": offset, "r": request})
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def decode(cursor: str | None, request: str, index_hash: str) -> int:
    """Offset from a cursor; raises InvalidParamsError when it does not belong to this request."""
    if not cursor:
        return 0
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()))
        offset = data["o"]
        valid = isinstance(offset, int) and offset >= 0
        same = data["r"] == request and data["i"] == index_hash[:16]
    except (binascii.Error, ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise InvalidParamsError("invalid pagination cursor") from None
    if not valid or not same:
        raise InvalidParamsError("pagination cursor does not belong to this request or index")
    return int(offset)
