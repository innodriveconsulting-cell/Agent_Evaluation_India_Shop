"""Retriever interface shared by every backend (BM25 now; Qdrant or hybrid later)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Filters:
    """Parsed UCP search filters. Categories are normalised (see filters.normalize_category)."""

    categories: tuple[str, ...] = ()
    price_min: int | None = None
    price_max: int | None = None

    @property
    def has_price(self) -> bool:
        """Whether a price bound is set."""
        return self.price_min is not None or self.price_max is not None

    @property
    def is_empty(self) -> bool:
        """Whether no filter narrows the result."""
        return not self.categories and not self.has_price

    def price_ok(self, amount: int, currency: str, catalog_currency: str) -> bool:
        """Whether one variant price passes the price bounds (inclusive)."""
        if not self.has_price:
            return True
        if currency != catalog_currency:
            return False
        low_ok = self.price_min is None or amount >= self.price_min
        high_ok = self.price_max is None or amount <= self.price_max
        return low_ok and high_ok


class Retriever(Protocol):
    """Ranks products for a query. Filters include or exclude; they never reorder."""

    def rank(self, query: str, filters: Filters) -> list[tuple[str, float]]:
        """Return ``(product_id, score)`` by score descending, then a total tie-break."""
        ...
