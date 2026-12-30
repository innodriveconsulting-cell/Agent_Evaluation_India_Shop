"""MCP tool definitions. Input schemas are the vendored UCP request schemas, inlined."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ..canonical import canonical
from ..constants import (
    CURRENCY,
    DEFAULT_PAGE_SIZE,
    MAX_LOOKUP_IDS,
    MAX_PAGE_SIZE,
    TOOL_GET_PRODUCT,
    TOOL_LOOKUP,
    TOOL_SEARCH,
)
from ..validation import (
    GET_PRODUCT_REQUEST,
    LOOKUP_REQUEST,
    SEARCH_REQUEST,
    dereference,
    meta_schema,
)


@dataclass(frozen=True)
class ToolDefinition:
    """Name, description and input schema of one tool."""

    name: str
    description: str
    input_schema: dict[str, Any]


def _arguments(request_uri: str) -> dict[str, Any]:
    # additionalProperties false: a misplaced argument (for example ``filters`` next to
    # ``catalog`` instead of inside it) is rejected with -32602 instead of being ignored, so a
    # search never silently runs without the filters the model asked for (pilot report, P7).
    return {
        "type": "object",
        "properties": {"meta": copy.deepcopy(meta_schema()), "catalog": dereference(request_uri)},
        "required": ["meta", "catalog"],
        "additionalProperties": False,
    }


def _filters_note(categories: Sequence[str]) -> str:
    return (
        "Filters combine with AND. 'categories' (OR, case-insensitive) accepts a top-level "
        "category, a category path or a product type. Valid values: "
        + "; ".join(categories)
        + f". 'price' min/max are integers in {CURRENCY} minor units (paise: Rs 999 = 99900), "
        "inclusive, applied to variant selling prices."
    )


def _describe_filters(schema: dict[str, Any], categories: Sequence[str]) -> None:
    filters = schema["properties"]["catalog"]["properties"]["filters"]
    filters["description"] = _filters_note(categories)


def search_definition(categories: Sequence[str]) -> ToolDefinition:
    """search_catalog definition."""
    schema = _arguments(SEARCH_REQUEST)
    _describe_filters(schema, categories)
    limit = schema["properties"]["catalog"]["properties"]["pagination"]["properties"]["limit"]
    limit["description"] = (
        f"Requested page size; default {DEFAULT_PAGE_SIZE}, values above {MAX_PAGE_SIZE} are "
        f"capped at {MAX_PAGE_SIZE}."
    )
    return ToolDefinition(
        TOOL_SEARCH,
        "Search the store catalog (UCP 2026-08-25 dev.ucp.shopping.catalog.search). Send a "
        "free-text 'query', filters, or both; filters alone browse. Results are paged with an "
        "opaque cursor. Prices are integers in minor units (INR paise).",
        canonical(schema),
    )


def lookup_definition(categories: Sequence[str]) -> ToolDefinition:
    """lookup_catalog definition."""
    schema = _arguments(LOOKUP_REQUEST)
    _describe_filters(schema, categories)
    ids = schema["properties"]["catalog"]["properties"]["ids"]
    ids["maxItems"] = MAX_LOOKUP_IDS
    return ToolDefinition(
        TOOL_LOOKUP,
        "Look up one or more products or variants by id (UCP 2026-08-25 "
        f"dev.ucp.shopping.catalog.lookup), at most {MAX_LOOKUP_IDS} ids per call. Each "
        "returned variant lists in 'inputs' which request ids resolved to it ('exact' for a "
        "variant id, 'featured' for a product id).",
        canonical(schema),
    )


def get_product_definition(categories: Sequence[str]) -> ToolDefinition:
    """get_product definition."""
    schema = _arguments(GET_PRODUCT_REQUEST)
    _describe_filters(schema, categories)
    return ToolDefinition(
        TOOL_GET_PRODUCT,
        "Get full detail for one product or variant id (UCP 2026-08-25 "
        "dev.ucp.shopping.catalog.lookup), with interactive option selection via 'selected' "
        "and 'preferences'. Option values carry 'available' and 'exists' signals.",
        canonical(schema),
    )


def all_definitions(categories: Sequence[str]) -> dict[str, ToolDefinition]:
    """The three tools, keyed by name."""
    defs = (
        get_product_definition(categories),
        lookup_definition(categories),
        search_definition(categories),
    )
    return {d.name: d for d in defs}
