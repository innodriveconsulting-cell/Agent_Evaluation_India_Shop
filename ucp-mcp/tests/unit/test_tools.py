import pytest

from fixtures import args, make_context
from ucp_mcp.canonical import canonical, dumps
from ucp_mcp.errors import InvalidParamsError
from ucp_mcp.tools.definitions import all_definitions
from ucp_mcp.tools.get_product import get_product
from ucp_mcp.tools.lookup import lookup_catalog
from ucp_mcp.tools.search import search_catalog
from ucp_mcp.validation import (
    ERROR_RESPONSE,
    GET_PRODUCT_RESPONSE,
    LOOKUP_RESPONSE,
    SEARCH_RESPONSE,
    response_errors,
    validate_arguments,
)

CTX = make_context()
DEFS = all_definitions(["Topwear", "Topwear > T-Shirt", "T-Shirt"])


def run(fn, tool, catalog, schema):
    a = args(catalog)
    validate_arguments(DEFS[tool].input_schema, a)
    out = canonical(fn(a, CTX))
    assert response_errors(schema, out) == []
    return out


def search(catalog):
    return run(search_catalog, "search_catalog", catalog, SEARCH_RESPONSE)


def test_search_valid_and_repeatable():
    first = dumps(search({"query": "men cotton t-shirt", "pagination": {"limit": 2}}))
    for _ in range(5):
        assert dumps(search({"query": "men cotton t-shirt", "pagination": {"limit": 2}})) == first


def test_pages_concatenate_to_full_list():
    full = [p["id"] for p in search({"query": "men", "pagination": {"limit": 50}})["products"]]
    got, cat = [], {"query": "men", "pagination": {"limit": 1}}
    while True:
        page = search(cat)
        got += [p["id"] for p in page["products"]]
        if not page["pagination"]["has_next_page"]:
            break
        cat = {"query": "men", "pagination": {"limit": 1, "cursor": page["pagination"]["cursor"]}}
    assert got == full and len(full) == 4


def test_empty_result_has_no_messages():
    out = search({"query": "zara"})
    assert out["products"] == [] and "messages" not in out
    assert out["pagination"] == {"has_next_page": False, "total_count": 0}


def test_search_needs_query_or_filter():
    with pytest.raises(InvalidParamsError):
        search_catalog(args({"query": "  "}), CTX)


def test_price_filter_also_narrows_variants():
    out = search({"query": "jeans", "filters": {"price": {"max": 155000}}})
    assert [v["id"] for v in out["products"][0]["variants"]] == ["FK-2-V01"]


def test_ignored_filters_warn():
    out = search(
        {"query": "jeans", "filters": {"price": {"max": 1}}, "context": {"currency": "USD"}}
    )
    assert out["messages"][0]["code"] == "price_filter_ignored"
    assert len(out["products"]) == 1


def lookup(catalog):
    return run(lookup_catalog, "lookup_catalog", catalog, LOOKUP_RESPONSE)


def test_lookup_dedup_inputs_and_not_found():
    out = lookup({"ids": ["FK-2-V02", "MY-1", "nope", "MY-1", "MY-1-V01", "FK-2"]})
    assert [p["id"] for p in out["products"]] == ["FK-2", "MY-1"]
    fk = out["products"][0]["variants"]
    assert [(v["id"], v["inputs"]) for v in fk] == [
        ("FK-2-V02", [{"id": "FK-2-V02", "match": "exact"}]),
        ("FK-2-V01", [{"id": "FK-2", "match": "featured"}]),
    ]
    my = out["products"][1]["variants"][0]["inputs"]
    assert my == [{"id": "MY-1", "match": "featured"}, {"id": "MY-1-V01", "match": "exact"}]
    assert out["messages"] == [{"code": "not_found", "content": "nope", "type": "info"}]


def test_lookup_filters_drop_products():
    out = lookup({"ids": ["AZ-1", "MY-1"], "filters": {"categories": ["saree"]}})
    assert [p["id"] for p in out["products"]] == ["MY-1"]


def test_lookup_batch_limit_is_invalid_params():
    with pytest.raises(InvalidParamsError):
        validate_arguments(
            DEFS["lookup_catalog"].input_schema, args({"ids": [str(i) for i in range(51)]})
        )
    with pytest.raises(InvalidParamsError):
        lookup_catalog(args({"ids": [str(i) for i in range(51)]}), CTX)


def get(catalog, schema=GET_PRODUCT_RESPONSE):
    return run(get_product, "get_product", catalog, schema)


def test_get_product_by_variant_id_puts_it_first():
    out = get({"id": "FK-2-V03"})["product"]
    assert out["variants"][0]["id"] == "FK-2-V03"
    assert out["selected"] == [
        {"label": "Black", "name": "Color"},
        {"label": "30", "name": "Size"},
    ]
    sizes = {v["label"]: (v["available"], v["exists"]) for v in out["options"][1]["values"]}
    assert sizes == {"30": (False, True), "32": (False, False)}


def test_get_product_relaxes_per_preferences():
    out = get(
        {
            "id": "FK-2",
            "selected": [{"name": "Color", "label": "Black"}, {"name": "Size", "label": "32"}],
            "preferences": ["Color", "Size"],
        }
    )["product"]
    assert out["selected"] == [{"label": "Black", "name": "Color"}]


def test_get_product_not_found_is_error_envelope():
    out = get({"id": "nope"}, ERROR_RESPONSE)
    assert out["ucp"]["status"] == "error"
    assert out["messages"] == [
        {
            "code": "not_found",
            "content": "Product not found: nope",
            "severity": "unrecoverable",
            "type": "error",
        }
    ]


def test_get_product_filters_removing_all_variants_is_recoverable():
    out = get({"id": "FK-2", "filters": {"price": {"max": 1}}}, ERROR_RESPONSE)
    assert out["messages"][0]["severity"] == "recoverable"


def test_duplicate_selected_names_invalid():
    with pytest.raises(InvalidParamsError):
        get_product(
            args(
                {
                    "id": "FK-2",
                    "selected": [
                        {"name": "Color", "label": "Blue"},
                        {"name": "color", "label": "Black"},
                    ],
                }
            ),
            CTX,
        )


def test_meta_ucp_agent_required():
    for bad in ({"catalog": {"query": "x"}}, {"meta": {}, "catalog": {"query": "x"}}):
        with pytest.raises(InvalidParamsError):
            validate_arguments(DEFS["search_catalog"].input_schema, bad)
