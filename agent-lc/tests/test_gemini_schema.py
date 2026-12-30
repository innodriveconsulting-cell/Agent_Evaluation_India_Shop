"""The Gemini harness variant ``tool_schema: json_schema`` against LangChain's conversion."""

import json

import pytest

from agent_lc.common.schemas.messages import ToolDefinition
from agent_lc.service.events import InvocationStatus
from agent_lc.service.rawdata import read_raw
from fakes import TOOLS, FakeTools
from test_closed_providers import db, run_turn

__all__ = ["db"]  # the fixture, imported for pytest

# The shape that LangChain's Gemini conversion mishandles (as ucp-mcp serves catalog.context):
# an optional object property built with allOf, next to an optional plain field.
SCHEMA = {
    "type": "object",
    "properties": {
        "meta": {"type": "object", "additionalProperties": True},
        "catalog": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "context": {
                    "additionalProperties": True,
                    "allOf": [
                        {"type": "object", "properties": {"address_country": {"type": "string"}}},
                        {"type": "object", "properties": {"currency": {"type": "string"}}},
                    ],
                },
            },
        },
    },
    "required": ["meta", "catalog"],
}


class ServedTools(FakeTools):
    @property
    def definitions(self):
        first = TOOLS[0]
        return [
            ToolDefinition(name=first.name, description=first.description, input_schema=SCHEMA),
            *TOOLS[1:],
        ]


def declarations(requests):
    _, body = requests[0]
    return {d["name"]: d for t in body["tools"] for d in t.get("functionDeclarations", [])}


@pytest.mark.anyio
async def test_langchain_conversion_is_kept_by_default(db, monkeypatch):
    result, conn, _, requests = await run_turn(db, "google", monkeypatch, tools=ServedTools())
    assert result.status is InvocationStatus.COMPLETED
    sent = declarations(requests)["search_catalog"]
    catalog = sent["parameters"]["properties"]["catalog"]
    assert catalog["properties"]["context"]["type"] == "STRING"  # the known LangChain behaviour
    assert "context" in catalog["required"]
    await conn.close()


@pytest.mark.anyio
async def test_json_schema_variant_sends_the_served_schema_unchanged(db, monkeypatch):
    result, conn, session, requests = await run_turn(
        db, "google", monkeypatch, tool_schema="json_schema", tools=ServedTools()
    )
    assert result.status is InvocationStatus.COMPLETED and result.reply == "Shirt P1."
    sent = declarations(requests)
    # the google-genai SDK writes the field in snake case; Gemini's API reads both spellings
    assert sent["search_catalog"]["parameters_json_schema"] == SCHEMA
    assert "parameters" not in sent["search_catalog"]
    assert {d.name for d in ServedTools().definitions} == set(sent)
    # what Gemini got is in the stored raw request, exactly as sent
    cur = await conn.execute(
        "SELECT r.body, r.encoding FROM agent_lc_v1.x_events e JOIN agent_lc_v1.x_raw_payloads r "
        "ON r.ref = e.payload->>'raw_request_ref' WHERE e.session_id = %s "
        "AND e.type = 'model_call' ORDER BY e.seq LIMIT 1",
        (session.session_id,),
    )
    body, encoding = await cur.fetchone()
    assert json.loads(read_raw(encoding, body)) == requests[0][1]
    await conn.close()


def test_json_schema_is_only_for_gemini():
    from agent_lc.service.profiles import Profile

    with pytest.raises(ValueError, match="Gemini variant"):
        Profile(app="x", version="1.0.0", provider="openai", model="m", tool_schema="json_schema")
