"""BM25 retriever with a source-neutral, deterministic tie-break.

Ties (and browse order) use ``sha256(catalog_version + ":" + product_id)`` and then the
product id, so no data source is favoured by its id prefix (AZ- < FK- < MY-) while every
order stays total and repeatable (docs/retrieval_design.md, Q3).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

import numpy as np
import numpy.typing as npt

from ..index.bm25_index import BM25Index
from .base import Filters
from .filters import FilterTable

IntArray = npt.NDArray[np.int64]


def tie_ranks(ids: Sequence[str], catalog_version: str) -> IntArray:
    """Position of each product in the tie-break order."""
    keys = [hashlib.sha256(f"{catalog_version}:{pid}".encode()).hexdigest() for pid in ids]
    order = sorted(range(len(ids)), key=lambda i: (keys[i], ids[i]))
    ranks = np.empty(len(ids), dtype=np.int64)
    ranks[np.asarray(order, dtype=np.int64)] = np.arange(len(ids), dtype=np.int64)
    return ranks


class BM25Retriever:
    """Retriever over a BM25Index and a FilterTable built from the same catalog rows."""

    def __init__(self, index: BM25Index, table: FilterTable, catalog_version: str) -> None:
        if index.ids != table.ids:
            raise ValueError("index and filter table are not aligned on product ids")
        self._index = index
        self._table = table
        self._ids = np.asarray(index.ids, dtype=object)
        self._tie = tie_ranks(index.ids, catalog_version)

    def rank(self, query: str, filters: Filters) -> list[tuple[str, float]]:
        """Rank by BM25 score desc, then tie-break. Filters-only requests browse."""
        mask = self._table.mask(filters)
        if not query.strip():
            candidates = np.arange(len(self._ids)) if mask is None else np.flatnonzero(mask)
            order = candidates[np.argsort(self._tie[candidates], kind="stable")]
            return [(str(self._ids[i]), 0.0) for i in order]
        token_ids = self._index.query_token_ids(query)
        if not token_ids:
            return []  # words given, none known: no match (not a browse)
        scores = self._index.scores(token_ids)
        hit = scores > 0.0
        if mask is not None:
            hit &= mask
        candidates = np.flatnonzero(hit)
        order = candidates[np.lexsort((self._tie[candidates], -scores[candidates]))]
        return [(str(self._ids[i]), float(scores[i])) for i in order]
