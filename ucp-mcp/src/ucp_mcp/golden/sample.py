"""Seeded, source-stratified lookup sample (C1): products resolve by product and variant id."""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from ..catalog import queries
from ..catalog.db import Database
from ..config import Settings
from ..constants import MAX_LOOKUP_IDS, TOOL_GET_PRODUCT, TOOL_LOOKUP
from ..validation import ERROR_RESPONSE, GET_PRODUCT_RESPONSE, LOOKUP_RESPONSE, response_errors
from .client import CallResult, run_calls, with_meta

MIN_PER_SOURCE = 100
GET_PRODUCT_COUNT = 100


def stratified_sample(
    rows: Sequence[tuple[str, str, str]], size: int, seed: int
) -> list[tuple[str, str]]:
    """``(product_id, variant_id)`` pairs, proportional per source with a floor per source."""
    by_source: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for product_id, variant_id, src in rows:
        by_source[src].append((product_id, variant_id))
    rng = random.Random(seed)
    total = len(rows)
    picked: list[tuple[str, str]] = []
    for src in sorted(by_source):
        pool = by_source[src]
        quota = max(MIN_PER_SOURCE, round(size * len(pool) / total))
        picked += rng.sample(pool, min(quota, len(pool)))
    return sorted(picked)


def _chunks(items: Sequence[str], size: int) -> list[list[str]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


def _check_lookup(
    result: CallResult, ids: list[str], match: str, owner: dict[str, str]
) -> list[str]:
    if result.structured is None:
        return [f"lookup error {result.error_code}: {result.error_message}"]
    problems = response_errors(LOOKUP_RESPONSE, result.structured)
    got = {
        i["id"]: (p["id"], i["match"])
        for p in result.structured["products"]
        for v in p["variants"]
        for i in v["inputs"]
    }
    for request_id in ids:
        if got.get(request_id) != (owner[request_id], match):
            problems.append(
                f"{request_id}: expected {(owner[request_id], match)}, got {got.get(request_id)}"
            )
    return problems


def _check_get(result: CallResult, product_id: str, variant_id: str | None) -> list[str]:
    s = result.structured
    if s is None or "product" not in s:
        return [f"get_product {variant_id or product_id}: {result.error_message or s}"]
    problems = response_errors(GET_PRODUCT_RESPONSE, s)
    if s["product"]["id"] != product_id:
        problems.append(
            f"get_product {variant_id or product_id}: wrong product {s['product']['id']}"
        )
    if variant_id and s["product"]["variants"][0]["id"] != variant_id:
        problems.append(f"get_product {variant_id}: variant is not first")
    return problems


def run_sample(url: str, settings: Settings, seed: int, size: int) -> int:
    """Run the sample against a server; prints a summary and returns an exit code."""
    db = Database(settings.database_url)
    db.open()
    rows = [
        (str(r["product_id"]), str(r["variant_id"]), str(r["source"]))
        for r in db.fetch_all(queries.compose(queries.ALL_IDS, settings.schema))
    ]
    db.close()
    sample = stratified_sample(rows, size, seed)
    owner = {pid: pid for pid, _ in sample} | {vid: pid for pid, vid in sample}
    by_product = _chunks([p for p, _ in sample], MAX_LOOKUP_IDS)
    by_variant = _chunks([v for _, v in sample], MAX_LOOKUP_IDS)
    singles = random.Random(seed + 1).sample(sample, min(GET_PRODUCT_COUNT, len(sample)))
    calls: list[tuple[str, Any]] = [(TOOL_LOOKUP, with_meta({"ids": ids})) for ids in by_product]
    calls += [(TOOL_LOOKUP, with_meta({"ids": ids})) for ids in by_variant]
    for pid, vid in singles:
        calls += [
            (TOOL_GET_PRODUCT, with_meta({"id": pid})),
            (TOOL_GET_PRODUCT, with_meta({"id": vid})),
        ]
    calls.append((TOOL_GET_PRODUCT, with_meta({"id": "does-not-exist"})))
    results = run_calls(url, calls)

    problems: list[str] = []
    n_p, n_v = len(by_product), len(by_variant)
    for ids, res in zip(by_product, results[:n_p], strict=True):
        problems += _check_lookup(res, ids, "featured", owner)
    for ids, res in zip(by_variant, results[n_p : n_p + n_v], strict=True):
        problems += _check_lookup(res, ids, "exact", owner)
    gets = results[n_p + n_v : -1]
    for (pid, vid), (r_p, r_v) in zip(
        singles, zip(gets[::2], gets[1::2], strict=True), strict=True
    ):
        problems += _check_get(r_p, pid, None) + _check_get(r_v, pid, vid)
    missing = results[-1].structured or {}
    problems += response_errors(ERROR_RESPONSE, missing)
    for p in problems[:20]:
        print("FAIL", p)
    print(
        f"{'FAILED' if problems else 'OK'}  seed={seed} products={len(sample)} "
        f"lookup_calls={n_p + n_v} get_product_calls={2 * len(singles) + 1} "
        f"problems={len(problems)}"
    )
    return 1 if problems else 0
