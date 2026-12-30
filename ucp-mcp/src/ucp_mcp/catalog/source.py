"""Catalog-wide reads: catalog version, index documents and the filter table inputs."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..canonical import dumps, sha256_text
from ..constants import INDEX_FIELD_NAMES
from ..errors import StartupCheckError
from . import queries
from .db import Database


@dataclass(frozen=True)
class IndexRow:
    """One product as seen by the index. Field order is the document order."""

    id: str
    title: str
    brand: str
    category: str
    material: str
    color: str
    size: str
    gender: str
    description: str

    def text(self) -> str:
        """Document text: the index fields joined by a space."""
        return " ".join(getattr(self, name) for name in INDEX_FIELD_NAMES)

    def as_list(self) -> list[str]:
        """Id followed by the index fields, for the docs hash."""
        return [self.id, *(getattr(self, name) for name in INDEX_FIELD_NAMES)]


@dataclass(frozen=True)
class CatalogRows:
    """Everything read once at startup or build time, all in product id order."""

    index_rows: tuple[IndexRow, ...]
    product_types: tuple[str, ...]
    variant_prices: tuple[tuple[str, int, str], ...]


def catalog_versions(db: Database, schema: str) -> list[str]:
    """All rows of catalog_versions, sorted."""
    rows = db.fetch_all(queries.compose(queries.CATALOG_VERSIONS, schema))
    return [str(r["version_id"]) for r in rows]


def check_catalog_version(db: Database, schema: str, expected: str) -> None:
    """Refuse unless the schema holds exactly the expected catalog version."""
    found = catalog_versions(db, schema)
    if found != [expected]:
        raise StartupCheckError(f"{schema}.catalog_versions is {found}, expected [{expected!r}]")


def server_info(db: Database) -> dict[str, str]:
    """Postgres version and whether sessions default to read-only (logged at startup)."""
    rows = db.fetch_all(queries.compose(queries.SERVER_INFO, "public"))
    return {key: str(value) for key, value in rows[0].items()}


def _text(value: object) -> str:
    return "" if value is None else str(value)


def read_catalog(db: Database, schema: str) -> CatalogRows:
    """Read the index documents, product types and variant prices (ordered by id)."""
    index_rows: list[IndexRow] = []
    product_types: list[str] = []
    for row in db.stream(queries.compose(queries.INDEX_DOCS, schema)):
        index_rows.append(
            IndexRow(
                id=str(row["id"]),
                **{name: _text(row[name]) for name in INDEX_FIELD_NAMES},
            )
        )
        product_types.append(_text(row["product_type"]))
    prices = tuple(
        (str(r["product_id"]), int(r["amount"]), str(r["currency"]))
        for r in db.stream(queries.compose(queries.VARIANT_PRICES, schema))
    )
    ids = [r.id for r in index_rows]
    if ids != sorted(ids) or len(set(ids)) != len(ids):
        raise StartupCheckError("index rows are not unique and in code-point id order")
    return CatalogRows(tuple(index_rows), tuple(product_types), prices)


def docs_hash(rows: Iterable[IndexRow]) -> str:
    """sha256 of the canonical JSON lines of the index rows."""
    return sha256_text("\n".join(dumps(r.as_list()) for r in rows))


def index_docs(rows: Sequence[IndexRow]) -> list[tuple[str, str]]:
    """``(product_id, text)`` pairs for the BM25 index."""
    return [(r.id, r.text()) for r in rows]
