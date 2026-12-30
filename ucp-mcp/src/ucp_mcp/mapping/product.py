"""UCP Product from a ProductBundle: the one mapping used by all three tools."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..catalog.repository import ProductBundle
from ..constants import METADATA_COLUMNS
from .common import (
    media,
    price_range,
    product_description,
    prune,
    rating,
    shown_category,
    tags,
)
from .conditions import BASELINE_CONDITION, Condition, CueSet, apply_condition
from .selection import Selection, signal_for
from .variant import build_variant


def product_options(bundle: ProductBundle) -> list[tuple[str, list[dict[str, Any]]]]:
    """Product options as ``(name, values)`` in option/value position order."""
    grouped: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in bundle.options:
        grouped.setdefault((int(row["option_position"]), str(row["name"])), []).append(
            {"id": row.get("values.id"), "label": row["values.label"]}
        )
    return [(name, values) for (_, name), values in sorted(grouped.items())]


def _metadata(bundle: ProductBundle) -> dict[str, Any]:
    row = bundle.product
    meta: dict[str, Any] = {key: row.get(column) for key, column in METADATA_COLUMNS}
    meta["attributes"] = row.get("attributes")
    return meta


def _options(bundle: ProductBundle, selection: Selection | None) -> list[dict[str, Any]]:
    out = []
    for name, values in product_options(bundle):
        shown = []
        for value in values:
            item = dict(value)
            if selection is not None:
                item["available"], item["exists"] = signal_for(selection, name, value["label"])
            shown.append(item)
        out.append({"name": name, "values": shown})
    return out


def build_product(
    bundle: ProductBundle,
    *,
    variant_ids: Sequence[str],
    inputs: Mapping[str, Sequence[dict[str, str]]] | None = None,
    selection: Selection | None = None,
    condition: Condition = BASELINE_CONDITION,
    cues: CueSet | None = None,
) -> dict[str, Any]:
    """Build one UCP Product.

    Args:
        bundle: rows of the product.
        variant_ids: variants to include, in response order (featured first).
        inputs: lookup only, request identifiers per variant id.
        selection: get_product only, effective selections and option signals.
        condition: condition applied after the product is built (baseline = unchanged);
            it changes the product only when the product is the condition's target.
        cues: the cue catalogue the condition's cue comes from.
    """
    rows = [bundle.variant(vid) for vid in variant_ids]
    variants = [
        build_variant(bundle, row, (inputs or {}).get(str(row["id"])))
        for row in rows
        if row is not None
    ]
    row = bundle.product
    product: dict[str, Any] = {
        "id": bundle.id,
        "handle": row.get("handle"),
        "title": row["title"],
        "description": product_description(row),
        "url": row.get("url"),
        "categories": [shown_category(c) for c in bundle.categories],
        "price_range": price_range([v["price"] for v in variants if v.get("price")]),
        "list_price_range": price_range(
            [v["list_price"] for v in variants if v.get("list_price")]
        ),
        "media": media(bundle.media),
        "options": _options(bundle, selection),
        "variants": variants,
        "rating": rating(row),
        "tags": tags(row.get("tags")),
        "metadata": _metadata(bundle),
    }
    if selection is not None:
        product["selected"] = [
            {"name": s["name"], "id": s.get("id"), "label": s["label"]} for s in selection.selected
        ]
    pruned: dict[str, Any] = prune(product)
    return apply_condition(pruned, condition, cues)
