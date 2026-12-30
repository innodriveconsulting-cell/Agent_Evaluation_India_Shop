"""Per-request product reads: resolve identifiers and fetch full product bundles."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from . import queries
from .db import Database, Row


@dataclass(frozen=True)
class ProductBundle:
    """All rows needed to build one UCP product, each list in database position order."""

    product: Row
    categories: list[Row] = field(default_factory=list)
    options: list[Row] = field(default_factory=list)
    variants: list[Row] = field(default_factory=list)
    variant_options: Mapping[str, list[Row]] = field(default_factory=dict)
    media: list[Row] = field(default_factory=list)
    variant_media: Mapping[str, list[Row]] = field(default_factory=dict)
    seller_links: Mapping[str, list[Row]] = field(default_factory=dict)
    barcodes: Mapping[str, list[Row]] = field(default_factory=dict)
    variant_categories: Mapping[str, list[Row]] = field(default_factory=dict)

    @property
    def id(self) -> str:
        """Product id."""
        return str(self.product["id"])

    def variant(self, variant_id: str) -> Row | None:
        """The variant row with this id, if it belongs to the product."""
        return next((v for v in self.variants if v["id"] == variant_id), None)


@dataclass(frozen=True)
class Resolution:
    """What a lookup identifier resolved to; ``variant_id`` is None for a product id."""

    product_id: str
    variant_id: str | None


class Repository(Protocol):
    """Read access the tools need. Implemented by Postgres and by test fakes."""

    def resolve(self, ids: Sequence[str]) -> dict[str, Resolution]:
        """Map each identifier that exists to its product (and variant)."""
        ...

    def bundles(self, product_ids: Sequence[str]) -> dict[str, ProductBundle]:
        """Fetch bundles for the given products (missing ids are absent)."""
        ...


def _group(rows: list[Row], key: str) -> dict[str, list[Row]]:
    grouped: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        grouped[str(row[key])].append(row)
    return dict(grouped)


class PgRepository:
    """Repository over base_schema_v0; one pipelined round trip per call."""

    def __init__(self, db: Database, schema: str) -> None:
        self._db = db
        self._schema = schema

    def resolve(self, ids: Sequence[str]) -> dict[str, Resolution]:
        """Resolve product ids and variant ids (they never collide in v0)."""
        if not ids:
            return {}
        rows = self._db.fetch_all(
            queries.compose(queries.RESOLVE_IDS, self._schema), {"ids": list(ids)}
        )
        out: dict[str, Resolution] = {}
        for row in rows:
            out.setdefault(str(row["input_id"]), Resolution(row["product_id"], row["variant_id"]))
        return out

    def bundles(self, product_ids: Sequence[str]) -> dict[str, ProductBundle]:
        """Fetch every table a product needs in one round trip."""
        ids = sorted(set(product_ids))
        if not ids:
            return {}
        names = (
            "PRODUCTS",
            "PRODUCT_CATEGORIES",
            "PRODUCT_OPTIONS",
            "VARIANTS",
            "VARIANT_OPTIONS",
            "MEDIA",
            "SELLER_LINKS",
            "BARCODES",
            "VARIANT_CATEGORIES",
        )
        results = self._db.fetch_many(
            [queries.with_ids(queries.ALL_STATEMENTS[n], self._schema, ids) for n in names]
        )
        return assemble(dict(zip(names, results, strict=True)))


def assemble(tables: Mapping[str, list[Row]]) -> dict[str, ProductBundle]:
    """Group fetched rows into bundles keyed by product id."""
    categories = _group(tables["PRODUCT_CATEGORIES"], "product_id")
    options = _group(tables["PRODUCT_OPTIONS"], "product_id")
    variants = _group(tables["VARIANTS"], "product_id")
    variant_options = _group(tables["VARIANT_OPTIONS"], "variant_id")
    product_media = [m for m in tables["MEDIA"] if m["variant_id"] is None]
    variant_media = _group(
        [m for m in tables["MEDIA"] if m["variant_id"] is not None], "variant_id"
    )
    media = _group(product_media, "product_id")
    links = _group(tables["SELLER_LINKS"], "variant_id")
    barcodes = _group(tables["BARCODES"], "variant_id")
    vcats = _group(tables["VARIANT_CATEGORIES"], "variant_id")
    out: dict[str, ProductBundle] = {}
    for product in tables["PRODUCTS"]:
        pid = str(product["id"])
        own = variants.get(pid, [])
        vids = {str(v["id"]) for v in own}

        def pick(source: Mapping[str, list[Row]], keep: set[str] = vids) -> dict[str, Any]:
            return {k: v for k, v in source.items() if k in keep}

        out[pid] = ProductBundle(
            product=product,
            categories=categories.get(pid, []),
            options=options.get(pid, []),
            variants=own,
            variant_options=pick(variant_options),
            media=media.get(pid, []),
            variant_media=pick(variant_media),
            seller_links=pick(links),
            barcodes=pick(barcodes),
            variant_categories=pick(vcats),
        )
    return out
