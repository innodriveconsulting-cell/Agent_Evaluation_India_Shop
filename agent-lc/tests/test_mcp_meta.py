"""UCP meta is filled by the harness: hidden from the model, set on every call."""

from agent_lc.service.tools.mcp import HARNESS_META, offered_schema, with_meta

SERVED = {
    "type": "object",
    "properties": {
        "meta": {"type": "object", "required": ["ucp-agent"]},
        "catalog": {"type": "object", "properties": {"query": {"type": "string"}}},
    },
    "required": ["meta", "catalog"],
    "additionalProperties": False,
}


def test_offered_schema_drops_meta_only():
    offered = offered_schema(SERVED)
    assert "meta" not in offered["properties"]
    assert offered["properties"]["catalog"] == SERVED["properties"]["catalog"]
    assert offered["required"] == ["catalog"]
    assert offered["additionalProperties"] is False


def test_offered_schema_leaves_the_served_schema_unchanged():
    offered_schema(SERVED)
    assert "meta" in SERVED["properties"]
    assert SERVED["required"] == ["meta", "catalog"]


def test_offered_schema_drops_an_empty_required_list():
    schema = {"type": "object", "properties": {"meta": {}}, "required": ["meta"]}
    assert offered_schema(schema) == {"type": "object", "properties": {}}


def test_with_meta_adds_the_harness_meta():
    args = {"catalog": {"query": "white shirt"}}
    sent = with_meta(args)
    assert sent == {"catalog": {"query": "white shirt"}, "meta": HARNESS_META}
    assert args == {"catalog": {"query": "white shirt"}}


def test_with_meta_replaces_a_meta_the_model_sent():
    sent = with_meta({"meta": {"ucp-agent": {"profile": "https://model.example"}}, "catalog": {}})
    assert sent["meta"] == HARNESS_META
    assert sent["meta"] is not HARNESS_META
