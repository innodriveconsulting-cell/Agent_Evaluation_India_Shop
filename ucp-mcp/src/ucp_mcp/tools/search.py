"""search_catalog (UCP 2026-08-25 catalog search, MCP binding)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..constants import CAP_SEARCH, DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from ..errors import InvalidParamsError
from ..mapping.product import build_product
from . import cursor, envelope
from .common import catalog_block, filters_and_messages, passing_variants
from .context import ToolContext


def search_catalog(arguments: Mapping[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Rank, page and map products. Returns the structuredContent dict (not yet canonical)."""
    catalog = catalog_block(arguments)
    query = str(catalog.get("query") or "").strip()
    filters, messages = filters_and_messages(catalog)
    if not query and filters.is_empty:
        raise InvalidParamsError("search_catalog needs a non-empty 'query' or at least one filter")
    pagination = catalog.get("pagination") or {}
    limit = min(int(pagination.get("limit") or DEFAULT_PAGE_SIZE), MAX_PAGE_SIZE)
    key = cursor.request_key(catalog)
    offset = cursor.decode(pagination.get("cursor"), key, ctx.index_hash)

    ranked = ctx.retriever.rank(query, filters)
    page_ids = [pid for pid, _ in ranked[offset : offset + limit]]
    bundles = ctx.repository.bundles(page_ids)
    missing = [pid for pid in page_ids if pid not in bundles]
    if missing:
        raise RuntimeError(f"ranked products missing from the database: {missing[:3]}")
    products = [
        build_product(
            bundles[pid],
            variant_ids=passing_variants(bundles[pid], filters),
            condition=ctx.condition,
            cues=ctx.cues,
        )
        for pid in page_ids
    ]
    has_next = offset + limit < len(ranked)
    page: dict[str, Any] = {"has_next_page": has_next, "total_count": len(ranked)}
    if has_next:
        page["cursor"] = cursor.encode(offset + limit, key, ctx.index_hash)
    response: dict[str, Any] = {
        "ucp": envelope.ucp(CAP_SEARCH),
        "products": products,
        "pagination": page,
    }
    if messages:
        response["messages"] = messages
    return response
