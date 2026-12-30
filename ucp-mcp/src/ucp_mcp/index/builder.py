"""Build the index artifact from base_schema_v0."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..catalog import source
from ..catalog.db import Database
from ..config import Settings
from ..logging_setup import log_event
from .artifact import save_artifact
from .bm25_index import BM25Index, BM25Params


def build_index(settings: Settings, db: Database, out_root: Path | None = None) -> dict[str, Any]:
    """Read the catalog, build BM25 and save ``<out_root>/<catalog_version>/``."""
    started = time.monotonic()
    source.check_catalog_version(db, settings.schema, settings.catalog_version)
    rows = source.read_catalog(db, settings.schema)
    params = BM25Params(k1=settings.k1, b=settings.b)
    index = BM25Index.build(source.index_docs(rows.index_rows), params)
    directory = (out_root or settings.index_root) / settings.catalog_version
    manifest = save_artifact(
        index,
        directory,
        catalog_version=settings.catalog_version,
        docs_hash=source.docs_hash(rows.index_rows),
    )
    log_event(
        "index_built",
        directory=str(directory),
        index_hash=manifest["index_hash"],
        docs_hash=manifest["docs_hash"],
        doc_count=manifest["doc_count"],
        seconds=round(time.monotonic() - started, 1),
    )
    return manifest
