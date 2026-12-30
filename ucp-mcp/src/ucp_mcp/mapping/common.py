"""Small helpers that turn base_schema_v0 rows into UCP fragments."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..constants import RESEARCH_TAXONOMY, SHOWN_TAXONOMY

Row = Mapping[str, Any]


def prune(obj: Any) -> Any:
    """Drop None values and empty dicts/lists recursively (UCP optional fields are absent)."""
    if isinstance(obj, dict):
        pruned = {key: prune(value) for key, value in obj.items()}
        return {key: value for key, value in pruned.items() if value not in (None, {}, [])}
    if isinstance(obj, list):
        return [prune(item) for item in obj if item is not None]
    return obj


def price(amount: int | None, currency: str | None) -> dict[str, Any] | None:
    """UCP Price (minor units) or None."""
    if amount is None or currency is None:
        return None
    return {"amount": int(amount), "currency": currency}


def description(row: Row) -> dict[str, str] | None:
    """Stored description formats, or None when the row has none."""
    found = {
        fmt: row[f"description.{fmt}"]
        for fmt in ("plain", "html", "markdown")
        if row.get(f"description.{fmt}") is not None
    }
    return found or None


def product_description(row: Row) -> dict[str, str]:
    """Product description as stored; ``{"plain": ""}`` when none exists.

    UCP requires a description object with at least one property, so an empty plain text is
    the schema-valid "no description". Nothing is invented (docs/retrieval_design.md, A10).
    """
    return description(row) or {"plain": ""}


def rating(row: Row) -> dict[str, Any] | None:
    """UCP Rating when the row has a rating value."""
    if row.get("rating.value") is None:
        return None
    return {
        "value": row["rating.value"],
        "scale_min": row.get("rating.scale_min"),
        "scale_max": row["rating.scale_max"],
        "count": row.get("rating.count"),
    }


def tags(value: str | None) -> list[str]:
    """Split a ``|``-separated tag string."""
    return [t.strip() for t in value.split("|") if t.strip()] if value else []


def media(rows: Sequence[Row]) -> list[dict[str, Any]]:
    """UCP Media list in stored position order."""
    return [
        {
            "type": m["type"],
            "url": m["url"],
            "alt_text": m.get("alt_text"),
            "width": m.get("width"),
            "height": m.get("height"),
        }
        for m in rows
    ]


def price_range(prices: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Min and max Price by amount (ties keep the first, i.e. variant order)."""
    if not prices:
        return None
    return {
        "min": min(prices, key=lambda p: p["amount"]),
        "max": max(prices, key=lambda p: p["amount"]),
    }


def shown_category(category: Mapping[str, Any]) -> dict[str, Any]:
    """A category as shown to the agent: the internal taxonomy name is replaced."""
    taxonomy = category.get("taxonomy")
    return {
        "value": category["value"],
        "taxonomy": SHOWN_TAXONOMY if taxonomy == RESEARCH_TAXONOMY else taxonomy,
    }
