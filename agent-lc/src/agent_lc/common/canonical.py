# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# harness/src/harness/canonical.py
"""Canonical JSON: the only serialisation used for hashes and IDs."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def dumps(obj: Any) -> str:
    """Serialise compactly with sorted keys; NaN and infinity are rejected."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def sha256_text(text: str) -> str:
    """Hex sha256 of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_json(obj: Any) -> str:
    """Hex sha256 of the canonical serialisation of obj."""
    return sha256_text(dumps(obj))
