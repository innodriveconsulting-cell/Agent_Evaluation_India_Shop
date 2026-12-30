"""get_product (UCP 2026-08-25 catalog lookup, single product; MCP binding)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..catalog.repository import ProductBundle
from ..constants import CAP_LOOKUP
from ..mapping.product import build_product, product_options
from ..mapping.selection import Candidate, check_unique, select
from ..mapping.variant import is_available, selected_options
from . import envelope
from .common import catalog_block, category_ok, filters_and_messages, passing_variants
from .context import ToolContext


def _not_found(content: str, severity: str) -> dict[str, Any]:
    return envelope.error_response(CAP_LOOKUP, [envelope.error("not_found", content, severity)])


def _candidates(bundle: ProductBundle, allowed: list[str]) -> list[Candidate]:
    return [
        Candidate(
            id=vid, options=tuple(selected_options(bundle, vid)), available=is_available(row)
        )
        for vid in allowed
        if (row := bundle.variant(vid)) is not None
    ]


def get_product(arguments: Mapping[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Full detail for one product or variant id. Returns the structuredContent dict."""
    catalog = catalog_block(arguments)
    request_id = str(catalog["id"])
    check_unique(list(catalog.get("selected") or []))  # input validation precedes resolution
    resolved = ctx.repository.resolve([request_id]).get(request_id)
    bundle = (
        ctx.repository.bundles([resolved.product_id]).get(resolved.product_id)
        if resolved
        else None
    )
    if resolved is None or bundle is None:
        return _not_found(f"Product not found: {request_id}", "unrecoverable")

    filters, messages = filters_and_messages(catalog)
    allowed = passing_variants(bundle, filters) if category_ok(bundle, filters) else []
    if resolved.variant_id is not None and resolved.variant_id not in allowed:
        allowed = []
    candidates = _candidates(bundle, allowed)
    if not candidates:
        return _not_found(
            f"No variant of {request_id} matches the requested filters", "recoverable"
        )

    options = [(name, values) for name, values in product_options(bundle)]
    selection = select(
        candidates,
        options,
        requested=list(catalog.get("selected") or []),
        preferences=[str(p) for p in catalog.get("preferences") or []],
        fixed_variant=resolved.variant_id,
    )
    product = build_product(
        bundle,
        variant_ids=selection.variant_ids,
        selection=selection,
        condition=ctx.condition,
        cues=ctx.cues,
    )
    response: dict[str, Any] = {"ucp": envelope.ucp(CAP_LOOKUP), "product": product}
    if messages:
        response["messages"] = messages
    return response
