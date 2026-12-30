"""Vendor the UCP 2026-08-25 JSON schemas used by the catalog tools.

Fetches the catalog search and lookup schemas, the error response, the MCP OpenRPC document
and every schema they reference (transitively), and writes them unchanged under
``schemas/ucp-2026-08-25/`` mirroring the ucp.dev URL paths. ``index.json`` lists each file
with its source URL and sha256.

Run from ``ucp-mcp/`` (standard library only)::

    python -I scripts/vendor_schemas.py
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

BASE = "https://ucp.dev/2026-08-25/"
ROOTS = (
    "schemas/shopping/catalog_search.json",
    "schemas/shopping/catalog_lookup.json",
    "schemas/common/types/error_response.json",
    "services/shopping/mcp.openrpc.json",
)
OUT = Path(__file__).resolve().parent.parent / "schemas" / "ucp-2026-08-25"
TIMEOUT_S = 30


def fetch(rel: str) -> bytes:
    """Download one document below BASE."""
    with urllib.request.urlopen(BASE + rel, timeout=TIMEOUT_S) as resp:  # noqa: S310 (fixed host)
        data: bytes = resp.read()
    json.loads(data)  # must be JSON
    return data


def refs(node: Any) -> Iterator[str]:
    """Yield every ``$ref`` string in a JSON document."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from refs(value)
    elif isinstance(node, list):
        for item in node:
            yield from refs(item)


def resolve(ref: str, current: str) -> str | None:
    """Turn a ``$ref`` into a path below BASE, or None for in-document refs."""
    target = ref.split("#", 1)[0]
    if not target:
        return None
    if target.startswith(BASE):
        return target[len(BASE) :]
    if target.startswith("http"):
        raise SystemExit(f"unexpected external $ref {ref!r} in {current}")
    parent = current.rsplit("/", 1)[0]
    parts: list[str] = []
    for piece in f"{parent}/{target}".split("/"):
        if piece == "..":
            parts.pop()
        elif piece not in ("", "."):
            parts.append(piece)
    return "/".join(parts)


def main() -> int:
    """Fetch the closure of ROOTS and write it with an index."""
    pending = list(ROOTS)
    seen: dict[str, bytes] = {}
    while pending:
        rel = pending.pop()
        if rel in seen:
            continue
        seen[rel] = fetch(rel)
        for ref in refs(json.loads(seen[rel])):
            target = resolve(ref, rel)
            if target and target not in seen:
                pending.append(target)
    index = {}
    for rel in sorted(seen):
        path = OUT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(seen[rel])
        index[rel] = {"url": BASE + rel, "sha256": hashlib.sha256(seen[rel]).hexdigest()}
    (OUT / "index.json").write_text(json.dumps(index, indent=1, sort_keys=True) + "\n")
    print(f"vendored {len(seen)} documents into {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
