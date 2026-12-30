"""A small synthetic catalog shaped like base_schema_v0, for tests without a database."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ucp_mcp.catalog.repository import ProductBundle, Resolution
from ucp_mcp.catalog.source import CatalogRows, IndexRow
from ucp_mcp.constants import AGENT_PROFILE_URL
from ucp_mcp.index.bm25_index import BM25Index, BM25Params
from ucp_mcp.mapping.conditions import CueSet
from ucp_mcp.retrieval.bm25 import BM25Retriever
from ucp_mcp.retrieval.filters import FilterTable
from ucp_mcp.tools.context import ToolContext

CV = "cv-test"

# id, title, brand, research-v1 path, material, colours, sizes, gender, description, prices
PRODUCTS: list[tuple[Any, ...]] = [
    (
        "AZ-1",
        "Men Cotton T-Shirt",
        "",
        "Topwear > T-Shirt",
        "",
        ["Black"],
        [],
        "men",
        None,
        [49900],
    ),
    (
        "AZ-2",
        "Men Cotton T-Shirt",
        "",
        "Topwear > T-Shirt",
        "",
        ["Black"],
        [],
        "men",
        None,
        [99900],
    ),
    (
        "FK-1",
        "Men Cotton T-Shirt",
        "",
        "Topwear > T-Shirt",
        "",
        ["Black"],
        [],
        "men",
        None,
        [100000],
    ),
    (
        "MY-1",
        "Women Silk Saree",
        "Kalki",
        "Ethnic Wear > Saree",
        "Silk",
        ["Red"],
        [],
        "women",
        "Banarasi silk saree with zari border",
        [450000],
    ),
    (
        "FK-2",
        "Slim Fit Blue Jeans",
        "Levis",
        "Bottomwear > Jeans",
        "Denim",
        ["Blue", "Black"],
        ["30", "32"],
        "men",
        "Stretch denim jeans",
        [150000, 160000, 170000],
    ),
]


def index_rows() -> list[IndexRow]:
    rows = []
    for pid, title, brand, cat, mat, colours, sizes, gender, desc, _ in PRODUCTS:
        rows.append(
            IndexRow(
                pid, title, brand, cat, mat, " ".join(colours), " ".join(sizes), gender, desc or ""
            )
        )
    return sorted(rows, key=lambda r: r.id)


def catalog_rows() -> CatalogRows:
    rows = index_rows()
    types = {p[0]: p[3].split(" > ")[1] for p in PRODUCTS}
    prices = sorted((p[0], amount, "INR") for p in PRODUCTS for amount in p[9])
    return CatalogRows(tuple(rows), tuple(types[r.id] for r in rows), tuple(prices))


def _variants(
    pid: str, colours: Sequence[str], sizes: Sequence[str], prices: Sequence[int]
) -> list[dict[str, Any]]:
    combos = [(c, s) for c in colours for s in (sizes or [None])][: len(prices)]
    out = []
    for pos, ((colour, size), amount) in enumerate(zip(combos, prices, strict=False)):
        out.append(
            {
                "id": f"{pid}-V{pos + 1:02d}",
                "product_id": pid,
                "position": pos,
                "sku": None,
                "handle": None,
                "title": " / ".join(x for x in (colour, size) if x),
                "description.plain": None,
                "description.html": None,
                "description.markdown": None,
                "url": None,
                "price.amount": amount,
                "price.currency": "INR",
                "list_price.amount": amount * 2,
                "list_price.currency": "INR",
                "availability.available": (pos != 2) if pid == "FK-2" else None,
                "availability.status": ("out_of_stock" if pos == 2 else "in_stock")
                if pid == "FK-2"
                else None,
                "rating.value": None,
                "rating.scale_max": None,
                "tags": None,
                "metadata": None,
                "seller.name": "Seller" if pid.startswith("FK") else None,
                "_colour": colour,
                "_size": size,
            }
        )
    return out


def bundles() -> dict[str, ProductBundle]:
    out = {}
    for pid, title, brand, cat, mat, colours, sizes, gender, desc, prices in PRODUCTS:
        variants = _variants(pid, colours, sizes, prices)
        vopts = {}
        for v in variants:
            opts = [
                {
                    "variant_id": v["id"],
                    "position": 0,
                    "name": "Color",
                    "id": None,
                    "label": v["_colour"],
                }
            ]
            if v["_size"]:
                opts.append(
                    {
                        "variant_id": v["id"],
                        "position": 1,
                        "name": "Size",
                        "id": None,
                        "label": v["_size"],
                    }
                )
            vopts[v["id"]] = opts
        options = [
            {
                "product_id": pid,
                "option_position": 0,
                "name": "Color",
                "value_position": i,
                "values.id": None,
                "values.label": c,
            }
            for i, c in enumerate(colours)
        ]
        options += [
            {
                "product_id": pid,
                "option_position": 1,
                "name": "Size",
                "value_position": i,
                "values.id": None,
                "values.label": s,
            }
            for i, s in enumerate(sizes)
        ]
        product = {
            "id": pid,
            "handle": None,
            "title": title,
            "description.plain": desc,
            "description.html": None,
            "description.markdown": None,
            "url": None,
            "rating.value": 4.3 if pid != "AZ-2" else None,
            "rating.scale_min": 1.0,
            "rating.scale_max": 5.0,
            "rating.count": 12,
            "tags": None,
            "metadata.brand": brand or None,
            "metadata.material": mat or None,
            "metadata.product_type": cat.split(" > ")[1],
            "metadata.gender": gender,
            "attributes": {"Fit": "Slim"} if pid == "FK-2" else None,
        }
        out[pid] = ProductBundle(
            product=product,
            categories=[{"product_id": pid, "value": cat, "taxonomy": "research-v1"}],
            options=options,
            variants=variants,
            variant_options=vopts,
            media=[
                {
                    "product_id": pid,
                    "variant_id": None,
                    "position": 0,
                    "type": "image",
                    "url": f"https://img.example/{pid}.jpg",
                    "alt_text": None,
                    "width": None,
                    "height": None,
                }
            ],
        )
    return out


class FakeRepository:
    def __init__(self) -> None:
        self._bundles = bundles()

    def resolve(self, ids: Sequence[str]) -> dict[str, Resolution]:
        out = {}
        for pid, b in self._bundles.items():
            if pid in ids:
                out[pid] = Resolution(pid, None)
            for v in b.variants:
                if v["id"] in ids:
                    out[v["id"]] = Resolution(pid, v["id"])
        return out

    def bundles(self, product_ids: Sequence[str]) -> dict[str, ProductBundle]:
        return {pid: self._bundles[pid] for pid in product_ids if pid in self._bundles}


def make_index(b: float = 0.75) -> BM25Index:
    return BM25Index.build([(r.id, r.text()) for r in index_rows()], BM25Params(1.2, b))


def make_context(cues: CueSet | None = None) -> ToolContext:
    index = make_index()
    retriever = BM25Retriever(index, FilterTable(catalog_rows()), CV)
    return ToolContext(retriever, FakeRepository(), index.index_hash, CV, cues=cues)


def args(catalog: dict[str, Any]) -> dict[str, Any]:
    return {
        "meta": {"ucp-agent": {"profile": AGENT_PROFILE_URL}},
        "catalog": catalog,
    }
