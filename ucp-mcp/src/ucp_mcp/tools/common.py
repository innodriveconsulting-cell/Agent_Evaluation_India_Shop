"""Helpers shared by the three tools."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..catalog.repository import ProductBundle
from ..constants import CURRENCY
from ..retrieval.base import Filters
from ..retrieval.filters import Note, category_keys, parse_filters
from . import envelope


def catalog_block(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The ``catalog`` argument (schema validation has already ensured it is an object)."""
    block: dict[str, Any] = dict(arguments["catalog"])
    return block


def filters_and_messages(catalog: Mapping[str, Any]) -> tuple[Filters, list[dict[str, Any]]]:
    """Parsed filters and warning messages for anything ignored."""
    filters, notes = parse_filters(catalog.get("filters"), catalog.get("context"))
    return filters, [_warning(n) for n in notes]


def _warning(note: Note) -> dict[str, Any]:
    return envelope.warning(note.code, note.content)


def category_ok(bundle: ProductBundle, filters: Filters) -> bool:
    """Whether the product passes the category filter."""
    if not filters.categories:
        return True
    research = next((c["value"] for c in bundle.categories), "")
    keys = category_keys(str(research), str(bundle.product.get("metadata.product_type") or ""))
    return any(c in keys for c in filters.categories)


def passing_variants(bundle: ProductBundle, filters: Filters) -> list[str]:
    """Variant ids (position order) whose price passes the filter."""
    return [
        str(v["id"])
        for v in bundle.variants
        if filters.price_ok(int(v["price.amount"]), str(v["price.currency"]), CURRENCY)
    ]
