"""UCP Variant from a variants row and its child rows."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from ..catalog.repository import ProductBundle
from ..constants import AVAILABILITY_DEFAULT
from .common import (
    Row,
    description,
    media,
    price,
    product_description,
    rating,
    shown_category,
    tags,
)


def availability(row: Row) -> dict[str, Any]:
    """Stored availability, or the documented default when the catalog has none."""
    available, status = row.get("availability.available"), row.get("availability.status")
    if available is None and status is None:
        return dict(AVAILABILITY_DEFAULT)
    return {"available": available, "status": status}


def is_available(row: Row) -> bool:
    """Effective availability used for get_product option signals."""
    return availability(row).get("available") is True


def _measure(row: Row, prefix: str) -> dict[str, Any] | None:
    if row.get(f"{prefix}.value") is None:
        return None
    return {
        "value": row[f"{prefix}.value"],
        "unit": row.get(f"{prefix}.unit"),
        "scale": row.get(f"{prefix}.scale"),
        "display_text": row.get(f"{prefix}.display_text"),
    }


def _quantity_unit(row: Row) -> dict[str, Any] | None:
    if not row.get("quantity_unit.unit"):
        return None
    return {
        "unit": row["quantity_unit.unit"],
        "scale": row.get("quantity_unit.scale"),
        "display_text": row.get("quantity_unit.display_text"),
        "increment": row.get("quantity_unit.increment"),
    }


def _unit_price(row: Row) -> dict[str, Any] | None:
    if row.get("unit_price.amount") is None:
        return None
    return {
        "amount": row["unit_price.amount"],
        "currency": row["unit_price.currency"],
        "measure": _measure(row, "unit_price.measure"),
        "reference": _measure(row, "unit_price.reference"),
    }


def _metadata(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def selected_options(bundle: ProductBundle, variant_id: str) -> list[dict[str, Any]]:
    """The variant's options as UCP Selected Options."""
    return [
        {"name": o["name"], "id": o.get("id"), "label": o["label"]}
        for o in bundle.variant_options.get(variant_id, [])
    ]


def build_variant(
    bundle: ProductBundle, row: Row, inputs: Sequence[dict[str, str]] | None = None
) -> dict[str, Any]:
    """One UCP Variant (unpruned). ``inputs`` is set for lookup responses only."""
    vid = str(row["id"])
    links = bundle.seller_links.get(vid, [])
    seller = None
    if row.get("seller.name") or links:
        seller = {
            "name": row.get("seller.name"),
            "links": [
                {"type": x["type"], "url": x["url"], "title": x.get("title")} for x in links
            ],
        }
    return {
        "id": vid,
        "sku": row.get("sku"),
        "barcodes": [
            {"type": b["type"], "value": b["value"]} for b in bundle.barcodes.get(vid, [])
        ],
        "handle": row.get("handle"),
        "title": row["title"],
        "description": description(row) or product_description(bundle.product),
        "url": row.get("url"),
        "categories": [shown_category(c) for c in bundle.variant_categories.get(vid, [])],
        "price": price(row["price.amount"], row["price.currency"]),
        "quantity_unit": _quantity_unit(row),
        "list_price": price(row.get("list_price.amount"), row.get("list_price.currency")),
        "unit_price": _unit_price(row),
        "availability": availability(row),
        "options": selected_options(bundle, vid),
        "media": media(bundle.variant_media.get(vid, [])),
        "rating": rating(row),
        "tags": tags(row.get("tags")),
        "metadata": _metadata(row.get("metadata")),
        "seller": seller,
        "inputs": list(inputs) if inputs else None,
    }
