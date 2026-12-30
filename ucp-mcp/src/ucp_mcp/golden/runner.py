"""Golden requests: record expected results once, then check they never change.

``tests/golden/requests.jsonl`` holds one entry per line::

    {"id": "g01", "intent": "men's t-shirts under Rs 1000", "tool": "search_catalog",
     "catalog": {...}, "pages": 3}

``pages`` (search only) follows the cursor for that many pages. ``record`` writes
``expected.json`` (ordered ids, total_count and the sha256 of every page's canonical
structuredContent) and ``review.md`` (human-readable results). ``check --repeat N`` replays
every entry N times and requires identical bytes and the recorded ids.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..canonical import dumps, dumps_pretty
from ..constants import MAX_PAGE_SIZE, TOOL_SEARCH
from .client import CallResult, call, run_sync, with_meta
from .review import write_review

Entry = dict[str, Any]


def load_requests(directory: Path) -> list[Entry]:
    """Entries of requests.jsonl, in file order; ids must be unique."""
    lines = (directory / "requests.jsonl").read_text(encoding="utf-8").splitlines()
    entries = [json.loads(line) for line in lines if line.strip()]
    ids = [e["id"] for e in entries]
    if len(ids) != len(set(ids)):
        raise SystemExit("duplicate golden ids")
    return entries


def result_ids(structured: dict[str, Any] | None) -> list[str]:
    """Product ids in a response (get_product: the product, then its variants)."""
    if not structured:
        return []
    if "product" in structured:
        product = structured["product"]
        return [product["id"], *(v["id"] for v in product.get("variants", []))]
    return [p["id"] for p in structured.get("products", [])]


async def _run_entry(client: Any, entry: Entry) -> list[CallResult]:
    pages, results = int(entry.get("pages", 1)), []
    catalog = dict(entry["catalog"])
    for _ in range(pages):
        result = await call(client, entry["tool"], with_meta(catalog))
        results.append(result)
        cursor = ((result.structured or {}).get("pagination") or {}).get("cursor")
        if not cursor:
            break
        catalog = {**catalog, "pagination": {**catalog.get("pagination", {}), "cursor": cursor}}
    return results


async def _concatenated_matches(client: Any, entry: Entry, pages: list[CallResult]) -> bool:
    """Pages joined equal one request with limit = sum of the page sizes (search only)."""
    size = sum(len(result_ids(p.structured)) for p in pages)
    if entry["tool"] != TOOL_SEARCH or len(pages) < 2 or size > MAX_PAGE_SIZE:
        return True
    catalog = {**entry["catalog"], "pagination": {"limit": size}}
    whole = await call(client, TOOL_SEARCH, with_meta(catalog))
    joined = [i for p in pages for i in result_ids(p.structured)]
    return joined == result_ids(whole.structured)


def _summary(pages: list[CallResult]) -> dict[str, Any]:
    first = pages[0].structured or {}
    return {
        "error_code": pages[0].error_code,
        "ids": [i for p in pages for i in result_ids(p.structured)],
        "pages": [p.sha256 for p in pages],
        "total_count": (first.get("pagination") or {}).get("total_count"),
    }


def run_golden(action: str, url: str, directory: Path, repeat: int = 1) -> int:
    """Record or check the golden set against a running server; returns an exit code."""
    from mcp import Client

    entries = load_requests(directory)

    async def main() -> int:
        async with Client(url) as client:
            if action == "record":
                return await _record(client, entries, directory)
            return await _check(client, entries, directory, max(1, repeat))

    return run_sync(main)


async def _record(client: Any, entries: Sequence[Entry], directory: Path) -> int:
    expected, shown = {}, []
    for entry in entries:
        pages = await _run_entry(client, entry)
        expected[entry["id"]] = _summary(pages)
        shown.append((entry, pages))
    (directory / "expected.json").write_text(dumps_pretty(expected), encoding="utf-8")
    write_review(directory / "review.md", shown)
    print(f"recorded {len(entries)} golden entries in {directory}")
    return 0


async def _check(client: Any, entries: Sequence[Entry], directory: Path, repeat: int) -> int:
    expected = json.loads((directory / "expected.json").read_text(encoding="utf-8"))
    failures: list[str] = []
    retries = 0
    for entry in entries:
        want = expected.get(entry["id"])
        texts: set[str] = set()
        for _ in range(repeat):
            pages = await _run_entry(client, entry)
            retries += sum(p.retries for p in pages)
            texts.add("\n".join(p.text or dumps([p.error_code, p.error_message]) for p in pages))
            if _summary(pages) != want:
                failures.append(f"{entry['id']}: differs from expected.json")
                break
            if any(p.text is not None and p.text != dumps(p.structured) for p in pages):
                failures.append(f"{entry['id']}: text content is not the canonical JSON")
                break
        if len(texts) > 1:
            failures.append(f"{entry['id']}: responses not byte-identical across repeats")
        if not await _concatenated_matches(client, entry, pages):
            failures.append(f"{entry['id']}: concatenated pages differ from one large page")
    for failure in failures:
        print("FAIL", failure)
    verdict = "FAILED" if failures else "OK"
    runs = len(entries) * repeat
    print(f"{verdict}  {len(entries)} golden entries x {repeat} = {runs} runs")
    print(f"transient server errors retried (not content differences): {retries}")
    return 1 if failures else 0
