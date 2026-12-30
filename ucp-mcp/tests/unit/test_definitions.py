import json

from jsonschema import Draft202012Validator

from ucp_mcp.canonical import dumps
from ucp_mcp.constants import TOOL_NAMES
from ucp_mcp.tools.definitions import all_definitions

DEFS = all_definitions(["Topwear", "Topwear > T-Shirt", "T-Shirt"])


def test_exactly_three_tools():
    assert (
        sorted(DEFS) == sorted(TOOL_NAMES) == ["get_product", "lookup_catalog", "search_catalog"]
    )


def test_input_schemas_are_valid_and_self_contained():
    for d in DEFS.values():
        Draft202012Validator.check_schema(d.input_schema)
        text = json.dumps(d.input_schema)
        assert "$ref" not in text, d.name
        assert d.input_schema["required"] == ["meta", "catalog"]
        assert d.input_schema["properties"]["meta"]["required"] == ["ucp-agent"]


def test_definitions_are_deterministic():
    again = all_definitions(["Topwear", "Topwear > T-Shirt", "T-Shirt"])
    assert {k: dumps(v.input_schema) for k, v in DEFS.items()} == {
        k: dumps(v.input_schema) for k, v in again.items()
    }


def test_valid_categories_and_limits_are_described():
    search = DEFS["search_catalog"].input_schema["properties"]["catalog"]["properties"]
    assert "Topwear > T-Shirt" in search["filters"]["description"]
    assert "paise" in search["filters"]["description"]
    assert "50" in search["pagination"]["properties"]["limit"]["description"]
    lookup = DEFS["lookup_catalog"].input_schema["properties"]["catalog"]["properties"]
    assert lookup["ids"]["maxItems"] == 50
