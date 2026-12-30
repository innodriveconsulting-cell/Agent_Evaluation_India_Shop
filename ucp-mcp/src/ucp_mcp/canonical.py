"""Canonical JSON: the only serialisation used for responses, hashes and the manifest."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical(obj: Any) -> Any:
    """Return a copy whose dicts have their keys inserted in sorted order (recursively).

    Serialisers that keep insertion order (pydantic, json) then emit sorted keys.
    """
    if isinstance(obj, dict):
        return {key: canonical(obj[key]) for key in sorted(obj)}
    if isinstance(obj, list | tuple):
        return [canonical(item) for item in obj]
    return obj


def dumps(obj: Any) -> str:
    """Serialise compactly with sorted keys; NaN and infinity are rejected."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def dumps_pretty(obj: Any) -> str:
    """Serialise for files people read (manifest, golden): sorted keys, one-space indent."""
    return json.dumps(obj, sort_keys=True, indent=1, ensure_ascii=False, allow_nan=False) + "\n"


def sha256_text(text: str) -> str:
    """Hex sha256 of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_json(obj: Any) -> str:
    """Hex sha256 of the canonical serialisation of obj."""
    return sha256_text(dumps(obj))


def sha256_bytes(data: bytes) -> str:
    """Hex sha256 of raw bytes."""
    return hashlib.sha256(data).hexdigest()
