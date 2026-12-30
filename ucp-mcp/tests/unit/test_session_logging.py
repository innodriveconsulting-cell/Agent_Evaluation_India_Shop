"""Session header, pass-through condition hook and exposure ground-truth logging."""

from fixtures import args, catalog_rows, make_context
from ucp_mcp.config import Settings
from ucp_mcp.mapping.conditions import CueSet
from ucp_mcp.retrieval.filters import FilterTable, valid_category_values
from ucp_mcp.server import runtime as runtime_module
from ucp_mcp.server.app import request_headers, session_id_from
from ucp_mcp.server.runtime import Runtime, execute, shown_ids
from ucp_mcp.tools.definitions import all_definitions

SESSION = "run-0123456789abcdef-a2"


def make_runtime():
    table = FilterTable(catalog_rows())
    definitions = all_definitions(valid_category_values(table.research_values))
    return Runtime(Settings(database_url="unused"), None, make_context(), definitions, {})


def test_session_header_parsing():
    assert session_id_from({"X-Session-Id": SESSION}) == SESSION
    assert session_id_from({"x-session-id": SESSION}) == SESSION
    assert session_id_from({"x-session-id": "bad value; drop table"}) is None
    assert session_id_from({"x-session-id": "x" * 200}) is None
    assert session_id_from(None) is None
    assert session_id_from({}) is None


def test_headers_from_handler_context():
    class Request:
        headers = {"x-session-id": SESSION}

    class RequestContext:
        request = Request()

    class TransportContext:
        class transport:  # noqa: N801
            headers = {"X-Session-Id": SESSION}

    assert session_id_from(request_headers(RequestContext())) == SESSION
    assert session_id_from(request_headers(TransportContext())) == SESSION
    assert request_headers(object()) is None


def test_condition_without_cue_is_baseline():
    assert CueSet.empty().condition(None, None).name == "baseline"
    assert CueSet.empty().condition("", "AZ-1").name == "baseline"


def test_execute_logs_session_and_shown_ids(monkeypatch):
    logged = []
    monkeypatch.setattr(runtime_module, "log_event", lambda e, **f: logged.append((e, f)))
    runtime = make_runtime()
    catalog = {"query": "shirt", "pagination": {"limit": 5}}
    with_header, text_a = execute(runtime, "search_catalog", args(catalog), SESSION)
    without, text_b = execute(runtime, "search_catalog", args(catalog))
    assert text_a == text_b  # the session never changes the response
    event, fields = logged[0]
    assert event == "tool_call"
    assert fields["session_id"] == SESSION
    assert fields["condition"] == "baseline"
    ids, variants = shown_ids(with_header)
    assert fields["item_ids"] == ids == [p["id"] for p in with_header["products"]]
    assert fields["variant_ids"] == variants
    assert logged[1][1]["session_id"] is None


def test_shown_ids_for_single_product():
    result = {"product": {"id": "P1", "variants": [{"id": "V1"}, {"id": "V2"}]}}
    assert shown_ids(result) == (["P1"], [["V1", "V2"]])
    assert shown_ids({"ucp": {}}) == ([], [])


def test_internal_taxonomy_name_is_never_shown():
    from ucp_mcp.mapping.common import shown_category

    assert shown_category({"value": "Topwear > T-Shirt", "taxonomy": "research-v1"}) == {
        "value": "Topwear > T-Shirt",
        "taxonomy": "store-v1",
    }
    runtime = make_runtime()
    _, text = execute(runtime, "search_catalog", args({"query": "shirt"}))
    assert "research" not in text.lower()
