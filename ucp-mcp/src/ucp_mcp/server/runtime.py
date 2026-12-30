"""Startup (all checks before serving) and the synchronous tool dispatch."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from ..canonical import canonical, dumps, sha256_json, sha256_text
from ..catalog import source
from ..catalog.db import Database
from ..catalog.repository import PgRepository
from ..config import Settings
from ..constants import TOOL_GET_PRODUCT, TOOL_LOOKUP, TOOL_SEARCH
from ..errors import InvalidParamsError, StartupCheckError
from ..index.artifact import check_against_catalog, load_artifact
from ..index.bm25_index import BM25Params
from ..index.builder import build_index
from ..logging_setup import log_event
from ..mapping.conditions import BASELINE, CueSet
from ..retrieval.bm25 import BM25Retriever
from ..retrieval.filters import FilterTable, valid_category_values
from ..tools.context import ToolContext
from ..tools.definitions import ToolDefinition, all_definitions
from ..tools.get_product import get_product
from ..tools.lookup import lookup_catalog
from ..tools.search import search_catalog
from ..validation import validate_arguments

ToolFn = Callable[[Mapping[str, Any], ToolContext], dict[str, Any]]
TOOLS: Mapping[str, ToolFn] = {
    TOOL_GET_PRODUCT: get_product,
    TOOL_LOOKUP: lookup_catalog,
    TOOL_SEARCH: search_catalog,
}


@dataclass(frozen=True)
class Runtime:
    """Everything a running server holds."""

    settings: Settings
    db: Database
    context: ToolContext
    definitions: Mapping[str, ToolDefinition]
    manifest: Mapping[str, Any]


def prepare(settings: Settings, *, build_if_missing: bool = True) -> Runtime:
    """Connect, verify catalog and index, and assemble the tools. Raises on any mismatch."""
    if settings.condition != BASELINE:
        raise StartupCheckError(
            f"UCP_CONDITION={settings.condition!r}: the server default is always baseline; "
            "conditions are chosen per session by the harness (X-Session-Cue)"
        )
    cues = CueSet.load(settings.cues_file) if settings.cues_file else CueSet.empty()
    log_event("cues_loaded", version=cues.version, hash=cues.hash, cues=sorted(cues.cues))
    db = Database(settings.database_url, max_size=settings.pool_max)
    db.open()
    log_event("db_connected", **source.server_info(db))
    source.check_catalog_version(db, settings.schema, settings.catalog_version)
    if build_if_missing and not (settings.index_dir / "manifest.json").exists():
        log_event("index_missing", directory=str(settings.index_dir))
        build_index(settings, db)
    index, manifest = load_artifact(settings.index_dir, BM25Params(settings.k1, settings.b))
    rows = source.read_catalog(db, settings.schema)
    check_against_catalog(
        manifest,
        catalog_version=settings.catalog_version,
        docs_hash=source.docs_hash(rows.index_rows),
        ids=[r.id for r in rows.index_rows],
    )
    table = FilterTable(rows)
    context = ToolContext(
        retriever=BM25Retriever(index, table, settings.catalog_version),
        repository=PgRepository(db, settings.schema),
        index_hash=index.index_hash,
        catalog_version=settings.catalog_version,
        cues=cues,
    )
    definitions = all_definitions(valid_category_values(table.research_values))
    log_event(
        "ready",
        catalog_version=settings.catalog_version,
        index_hash=index.index_hash,
        docs_hash=manifest["docs_hash"],
        products=len(rows.index_rows),
        cue_set=cues.version,
    )
    return Runtime(settings, db, context, definitions, manifest)


def shown_ids(result: Mapping[str, Any]) -> tuple[list[str], list[list[str]]]:
    """Product ids in response order, and each product's variant ids in order.

    This is the exposure ground truth logged per call: position i of ``item_ids`` is the
    product shown at position i + 1.
    """
    products = result.get("products")
    if products is None:
        products = [result["product"]] if "product" in result else []
    item_ids = [str(p.get("id")) for p in products]
    variant_ids = [[str(v.get("id")) for v in p.get("variants", [])] for p in products]
    return item_ids, variant_ids


def execute(
    runtime: Runtime,
    name: str,
    arguments: Mapping[str, Any],
    session_id: str | None = None,
    cue: str | None = None,
    target: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Validate, run and serialise one tool call; returns (structuredContent, its JSON text).

    ``session_id``, ``cue`` and ``target`` come from the X-Session-Id, X-Session-Cue and
    X-Session-Target headers. The cue and target choose the condition applied to the built
    products (the target product only); all three are logged with the ids shown. They never
    change which products are returned or their order.

    Raises InvalidParamsError for invalid arguments (the server maps it to JSON-RPC -32602)
    and CueError for an unknown cue (a configuration error: the client gets the fixed
    internal-error message, the detail is logged).
    """
    started = time.monotonic()
    request_sha = sha256_json({"arguments": dict(arguments), "tool": name})
    cues = runtime.context.cues or CueSet.empty()
    condition = cues.condition(cue, target)
    context = replace(runtime.context, condition=condition)
    try:
        validate_arguments(runtime.definitions[name].input_schema, dict(arguments))
        result = canonical(TOOLS[name](arguments, context))
    except InvalidParamsError:
        log_event(
            "tool_call",
            tool=name,
            session_id=session_id,
            request_sha256=request_sha,
            status="invalid_params",
        )
        raise
    text = dumps(result)
    item_ids, variant_ids = shown_ids(result)
    log_event(
        "tool_call",
        tool=name,
        session_id=session_id,
        condition=condition.name,
        target=condition.target,
        item_ids=item_ids,
        variant_ids=variant_ids,
        catalog_version=runtime.context.catalog_version,
        index_hash=runtime.context.index_hash,
        request_sha256=request_sha,
        response_sha256=sha256_text(text),
        n_products=len(result.get("products", [])) + (1 if "product" in result else 0),
        status=str(result.get("ucp", {}).get("status", "success")),
        ms=round((time.monotonic() - started) * 1000, 1),
    )
    return result, text
