"""C1 against a running server (UCP_MCP_URL), over MCP streamable HTTP.

Deselected by default (pyproject addopts); run with ``-m integration``. Never skipped: an
unset URL or an unreachable server is a failure.
"""

import json
import os
import urllib.request
from urllib.parse import urlsplit

import pytest

from ucp_mcp.canonical import dumps
from ucp_mcp.golden.client import list_tool_names, run_calls, run_sync, with_meta
from ucp_mcp.validation import (
    ERROR_RESPONSE,
    GET_PRODUCT_RESPONSE,
    LOOKUP_RESPONSE,
    SEARCH_RESPONSE,
    response_errors,
)

URL = os.environ.get("UCP_MCP_URL", "")
pytestmark = pytest.mark.integration
INVALID_PARAMS = -32602


@pytest.fixture(scope="module", autouse=True)
def server_is_up() -> None:
    """Fail with one clear message when the server is not reachable, before any MCP call."""
    if not URL:
        pytest.fail("UCP_MCP_URL is not set; these tests need a running server", pytrace=False)
    health = urlsplit(URL)._replace(path="/healthz", query="").geturl()
    try:
        with urllib.request.urlopen(health, timeout=10) as response:
            status = json.load(response).get("status")
    except OSError as e:
        pytest.fail(
            f"ucp-mcp not reachable at {health} ({e}); start it with `docker compose up -d` "
            "and run without --no-deps",
            pytrace=False,
        )
    if status != "ok":
        pytest.fail(f"ucp-mcp at {health} reports status {status!r}", pytrace=False)


def one(tool, arguments):
    return run_calls(URL, [(tool, arguments)])[0]


def test_lists_exactly_three_tools():
    names = run_sync(lambda: list_tool_names(URL))
    assert names == ["get_product", "lookup_catalog", "search_catalog"]


def test_search_validates_and_text_is_canonical_structured_content():
    query = {"query": "men cotton t-shirt", "filters": {"categories": ["T-Shirt"]}}
    r = one("search_catalog", with_meta(query))
    assert response_errors(SEARCH_RESPONSE, r.structured) == []
    assert r.text == dumps(r.structured)
    assert r.structured["products"] and r.structured["pagination"]["has_next_page"]


def test_lookup_and_get_product_round_trip():
    page = one("search_catalog", with_meta({"query": "silk saree", "pagination": {"limit": 3}}))
    product = page.structured["products"][0]
    variant = product["variants"][0]["id"]
    look = one("lookup_catalog", with_meta({"ids": [product["id"], variant, "missing-id"]}))
    assert response_errors(LOOKUP_RESPONSE, look.structured) == []
    inputs = look.structured["products"][0]["variants"][0]["inputs"]
    assert inputs == [
        {"id": product["id"], "match": "featured"},
        {"id": variant, "match": "exact"},
    ]
    assert look.structured["messages"] == [
        {"code": "not_found", "content": "missing-id", "type": "info"}
    ]
    got = one("get_product", with_meta({"id": variant}))
    assert response_errors(GET_PRODUCT_RESPONSE, got.structured) == []
    assert got.structured["product"]["variants"][0]["id"] == variant


def test_get_product_not_found_envelope():
    r = one("get_product", with_meta({"id": "no-such-product"}))
    assert response_errors(ERROR_RESPONSE, r.structured) == []
    assert r.structured["ucp"]["status"] == "error"
    assert r.structured["messages"][0]["severity"] == "unrecoverable"


def test_empty_search_result_has_no_messages():
    r = one("search_catalog", with_meta({"query": "qqqzzzxxx"}))
    assert r.structured["products"] == [] and "messages" not in r.structured


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("search_catalog", {"catalog": {"query": "kurta"}}),
        ("search_catalog", {"meta": {}, "catalog": {"query": "kurta"}}),
        ("search_catalog", with_meta({})),
        ("search_catalog", with_meta({"query": "kurta", "pagination": {"cursor": "bogus"}})),
        ("search_catalog", with_meta({"query": "kurta", "pagination": {"limit": 0}})),
        ("lookup_catalog", with_meta({"ids": [f"id-{i}" for i in range(51)]})),
        ("lookup_catalog", with_meta({"ids": []})),
        (
            "get_product",
            with_meta(
                {
                    "id": "x",
                    "selected": [{"name": "Color", "label": "a"}, {"name": "Color", "label": "b"}],
                }
            ),
        ),
        ("no_such_tool", with_meta({"query": "x"})),
    ],
)
def test_invalid_requests_are_jsonrpc_invalid_params(tool, arguments):
    r = one(tool, arguments)
    assert r.structured is None
    assert r.error_code == INVALID_PARAMS, r.error_message


def test_cursor_from_another_query_is_rejected():
    first = one("search_catalog", with_meta({"query": "kurta", "pagination": {"limit": 2}}))
    cursor = first.structured["pagination"]["cursor"]
    other = one("search_catalog", with_meta({"query": "saree", "pagination": {"cursor": cursor}}))
    assert other.error_code == INVALID_PARAMS
