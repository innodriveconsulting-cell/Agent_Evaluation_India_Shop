"""lookup_catalog (UCP 2026-08-25 catalog lookup, batch; MCP binding)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..catalog.repository import ProductBundle, Resolution
from ..constants import CAP_LOOKUP, MAX_LOOKUP_IDS
from ..errors import InvalidParamsError
from ..mapping.product import build_product
from ..retrieval.base import Filters
from . import envelope
from .common import catalog_block, category_ok, filters_and_messages, passing_variants
from .context import ToolContext


def _dedupe(ids: list[Any]) -> list[str]:
    seen: dict[str, None] = {}
    for value in ids:
        seen.setdefault(str(value), None)
    return list(seen)


def _featured(bundle: ProductBundle) -> str:
    return str(bundle.variants[0]["id"])


def _correlate(
    ids: list[str], found: Mapping[str, Resolution], bundles: Mapping[str, ProductBundle]
) -> dict[str, dict[str, list[dict[str, str]]]]:
    """Product id -> variant id -> inputs, all in request order."""
    out: dict[str, dict[str, list[dict[str, str]]]] = {}
    for request_id in ids:
        res = found.get(request_id)
        if res is None or res.product_id not in bundles or not bundles[res.product_id].variants:
            continue
        bundle = bundles[res.product_id]
        variant = res.variant_id or _featured(bundle)
        match = "exact" if res.variant_id else "featured"
        variants = out.setdefault(res.product_id, {})
        variants.setdefault(variant, []).append({"id": request_id, "match": match})
    return out


def _product(
    bundle: ProductBundle,
    inputs: dict[str, list[dict[str, str]]],
    filters: Filters,
    ctx: ToolContext,
) -> dict[str, Any] | None:
    if not category_ok(bundle, filters):
        return None
    allowed = set(passing_variants(bundle, filters))
    variant_ids = [vid for vid in inputs if vid in allowed]
    if not variant_ids:
        return None
    return build_product(
        bundle, variant_ids=variant_ids, inputs=inputs, condition=ctx.condition, cues=ctx.cues
    )


def lookup_catalog(arguments: Mapping[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Resolve product and variant ids. Returns the structuredContent dict."""
    catalog = catalog_block(arguments)
    raw_ids = list(catalog["ids"])
    if len(raw_ids) > MAX_LOOKUP_IDS:
        raise InvalidParamsError(
            f"lookup_catalog accepts at most {MAX_LOOKUP_IDS} ids per request"
        )
    ids = _dedupe(raw_ids)
    filters, messages = filters_and_messages(catalog)
    found = ctx.repository.resolve(ids)
    bundles = ctx.repository.bundles(sorted({r.product_id for r in found.values()}))
    correlated = _correlate(ids, found, bundles)
    products = [
        product
        for pid, inputs in correlated.items()
        if (product := _product(bundles[pid], inputs, filters, ctx)) is not None
    ]
    messages += [envelope.info("not_found", i) for i in ids if i not in found]
    response: dict[str, Any] = {"ucp": envelope.ucp(CAP_LOOKUP), "products": products}
    if messages:
        response["messages"] = messages
    return response
