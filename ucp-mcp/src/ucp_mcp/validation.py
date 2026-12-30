"""JSON Schema validation against the vendored UCP 2026-08-25 schemas."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from referencing import Registry, Resource

from .errors import InvalidParamsError

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas" / "ucp-2026-08-25"
BASE = "https://ucp.dev/2026-08-25/"
SEARCH_RESPONSE = BASE + "schemas/shopping/catalog_search.json#/$defs/search_response"
LOOKUP_RESPONSE = BASE + "schemas/shopping/catalog_lookup.json#/$defs/lookup_response"
GET_PRODUCT_RESPONSE = BASE + "schemas/shopping/catalog_lookup.json#/$defs/get_product_response"
ERROR_RESPONSE = BASE + "schemas/common/types/error_response.json"
SEARCH_REQUEST = BASE + "schemas/shopping/catalog_search.json#/$defs/search_request"
LOOKUP_REQUEST = BASE + "schemas/shopping/catalog_lookup.json#/$defs/lookup_request"
GET_PRODUCT_REQUEST = BASE + "schemas/shopping/catalog_lookup.json#/$defs/get_product_request"
_DROP = ("$schema", "$id", "$defs")


def schema_dir() -> Path:
    """Directory of the vendored schemas (``UCP_SCHEMA_DIR`` overrides the source-tree path)."""
    return Path(os.environ.get("UCP_SCHEMA_DIR", str(SCHEMA_DIR)))


@cache
def registry() -> Registry:
    """Registry of every vendored schema that has an ``$id``."""
    resources = []
    for path in sorted(schema_dir().rglob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and "$id" in doc:
            resources.append((doc["$id"], Resource.from_contents(doc)))
    return Registry().with_resources(resources)


def meta_schema() -> dict[str, Any]:
    """The MCP ``meta`` parameter schema from the vendored OpenRPC document."""
    doc = json.loads((schema_dir() / "services/shopping/mcp.openrpc.json").read_text("utf-8"))
    meta: dict[str, Any] = doc["components"]["schemas"]["meta"]
    return meta


def dereference(uri: str) -> dict[str, Any]:
    """A self-contained copy of the schema at uri, with every ``$ref`` inlined."""
    resolved = registry().resolver().lookup(uri)
    result: dict[str, Any] = _inline(resolved.contents, resolved.resolver, ())
    return result


def _inline(node: Any, resolver: Any, stack: tuple[int, ...]) -> Any:
    if isinstance(node, list):
        return [_inline(item, resolver, stack) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        ref = node["$ref"]
        target = resolver.lookup(ref)
        key = id(target.contents)  # cycle guard: the same target object on the current path
        inner = {} if key in stack else _inline(target.contents, target.resolver, (*stack, key))
        siblings = {k: _inline(v, resolver, stack) for k, v in node.items() if k != "$ref"}
        constraints = {k: v for k, v in siblings.items() if k not in ("description", "title")}
        if constraints:
            notes = {k: siblings[k] for k in siblings if k not in constraints}
            return {"allOf": [inner, constraints], **notes}
        return {**inner, **siblings}
    return {k: _inline(v, resolver, stack) for k, v in node.items() if k not in _DROP}


@cache
def _response_validator(uri: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": uri}, registry=registry())


def response_errors(uri: str, instance: Any) -> list[str]:
    """Validation errors of a response against a UCP response schema (empty when valid)."""
    errors = sorted(_response_validator(uri).iter_errors(instance), key=lambda e: list(e.path))
    return [f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}" for e in errors]


def validate_arguments(schema: Mapping[str, Any], arguments: Any) -> None:
    """Raise InvalidParamsError (-32602) when tool arguments do not match the input schema."""
    error = best_match(Draft202012Validator(dict(schema)).iter_errors(arguments))
    if error is not None:
        path = "/".join(str(p) for p in error.absolute_path) or "(root)"
        raise InvalidParamsError(f"invalid arguments at {path}: {error.message}", {"path": path})
