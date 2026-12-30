"""Category and price filters: request parsing and a vectorised filter table."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from ..catalog.source import CatalogRows
from ..constants import CURRENCY
from .base import Filters

BoolArray = npt.NDArray[np.bool_]
IntArray = npt.NDArray[np.int64]
SUPPORTED_FILTERS = ("categories", "price")
_SEPARATOR = re.compile(r"\s*>\s*")
_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class Note:
    """A non-fatal remark about the request, returned to the agent as a warning message."""

    code: str
    content: str


def normalize_category(value: str) -> str:
    """Case-fold, collapse spaces and normalise ' > ' separators."""
    folded = _SPACES.sub(" ", value.strip()).casefold()
    return _SEPARATOR.sub(" > ", folded)


def category_keys(research_value: str, product_type: str) -> frozenset[str]:
    """Values a product matches: research-v1 path, product type and top-level category."""
    keys = {normalize_category(research_value), normalize_category(product_type)}
    if " > " in normalize_category(research_value):
        keys.add(normalize_category(research_value).split(" > ", 1)[0])
    return frozenset(k for k in keys if k)


def valid_category_values(research_values: Sequence[str]) -> list[str]:
    """Display list for the tool description: top-level categories, paths and product types."""
    values = {v for v in research_values if v}
    top = {v.split(" > ", 1)[0] for v in values if " > " in v}
    types = {v.split(" > ", 1)[1] for v in values if " > " in v}
    return sorted(top) + sorted(values) + sorted(types - top)


def parse_filters(
    raw: Mapping[str, Any] | None, context: Mapping[str, Any] | None
) -> tuple[Filters, list[Note]]:
    """Turn request filters into Filters plus notes about anything ignored."""
    raw = raw or {}
    notes = [
        Note("filter_ignored", f"Filter '{key}' is not supported and was ignored.")
        for key in sorted(raw)
        if key not in SUPPORTED_FILTERS
    ]
    categories = tuple(
        sorted({normalize_category(str(c)) for c in raw.get("categories") or [] if str(c).strip()})
    )
    price = raw.get("price") or {}
    low, high = price.get("min"), price.get("max")
    currency = str((context or {}).get("currency") or CURRENCY).upper()
    if (low is not None or high is not None) and currency != CURRENCY:
        notes.append(
            Note(
                "price_filter_ignored",
                f"Price filter in {currency} was ignored: this catalog is priced in {CURRENCY} "
                "and currency conversion is not supported.",
            )
        )
        low = high = None
    return Filters(categories, low, high), notes


class FilterTable:
    """Per-product category keys and per-variant prices, aligned with the index order."""

    def __init__(self, rows: CatalogRows) -> None:
        self.ids: tuple[str, ...] = tuple(r.id for r in rows.index_rows)
        position = {pid: i for i, pid in enumerate(self.ids)}
        members: dict[str, list[int]] = defaultdict(list)
        for i, (row, ptype) in enumerate(zip(rows.index_rows, rows.product_types, strict=True)):
            for key in category_keys(row.category, ptype):
                members[key].append(i)
        self._by_key: dict[str, IntArray] = {
            k: np.asarray(v, dtype=np.int64) for k, v in sorted(members.items())
        }
        self._price_product = np.asarray(
            [position[pid] for pid, _, _ in rows.variant_prices], dtype=np.int64
        )
        self._price_amount = np.asarray([a for _, a, _ in rows.variant_prices], dtype=np.int64)
        self._price_in_currency = np.asarray(
            [c == CURRENCY for _, _, c in rows.variant_prices], dtype=np.bool_
        )
        self.research_values: tuple[str, ...] = tuple(
            sorted({r.category for r in rows.index_rows})
        )

    def mask(self, filters: Filters) -> BoolArray | None:
        """Boolean mask over products, or None when no filter applies."""
        if filters.is_empty:
            return None
        mask = np.ones(len(self.ids), dtype=np.bool_)
        if filters.categories:
            cat = np.zeros(len(self.ids), dtype=np.bool_)
            for key in filters.categories:
                members = self._by_key.get(key)
                if members is not None:
                    cat[members] = True
            mask &= cat
        if filters.has_price:
            ok = self._price_in_currency.copy()
            if filters.price_min is not None:
                ok &= self._price_amount >= filters.price_min
            if filters.price_max is not None:
                ok &= self._price_amount <= filters.price_max
            price = np.zeros(len(self.ids), dtype=np.bool_)
            price[self._price_product[ok]] = True
            mask &= price
        return mask
