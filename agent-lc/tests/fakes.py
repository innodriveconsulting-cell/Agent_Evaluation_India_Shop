"""Setup helpers for the agent-lc tests (first copied from agent/tests/fakes.py, 2026-11-02).

Sessions use real profiles from ``registry/``. ``FakeTools`` is an in-process tool stub for
the engine unit tests only; the API, worker and golden tests use the real ucp-mcp.
``responses_server`` is a scripted OpenAI Responses endpoint (no model is called).
"""

import json

import psycopg
from fastapi import FastAPI, Request

from agent_lc.common.canonical import dumps
from agent_lc.common.registry import load_registry
from agent_lc.common.schemas.events import RawPayload
from agent_lc.common.schemas.messages import ToolDefinition, ToolResultPart, user_text
from agent_lc.service.profiles import LoadedProfile, ProfileSet
from agent_lc.service.queue import enqueue_turn
from agent_lc.service.store import (
    create_caller,
    create_session,
    get_session,
    load_events,
    register_profiles,
)
from agent_lc.service.tools.base import ToolOutcome

SCHEMA = "agent_lc_v1"
TOOLS = tuple(
    ToolDefinition(
        name=n,
        description=f"{n} tool",
        input_schema={"type": "object", "properties": {"meta": {}, "catalog": {}}},
    )
    for n in ("search_catalog", "lookup_catalog", "get_product")
)
ARGS = {
    "meta": {"ucp-agent": {"profile": "https://example.com/tests"}},
    "catalog": {"query": "white shirt", "filters": {"price": {"max": 80000}}},
}


class FakeTools:
    def __init__(self, fail_with=None, reject=False):
        self.calls = []
        self.fail_with = fail_with
        self.reject = reject

    @property
    def definitions(self):
        return TOOLS

    async def call(self, call, store_raw):
        self.calls.append(call)
        if self.fail_with is not None:
            raise self.fail_with
        if self.reject:
            body = dumps({"error": {"code": -32602, "message": "'meta' is a required property"}})
            ref = await store_raw(
                RawPayload(source=call.tool_name, content_type="application/json", body=body)
            )
            return ToolOutcome(
                ToolResultPart(call_id=call.call_id, content=body, is_error=True),
                ref,
                "invalid_arguments",
            )
        body = dumps({"products": [{"id": "P1", "title": "Shirt P1"}]})
        ref = await store_raw(
            RawPayload(source=call.tool_name, content_type="application/json", body=body)
        )
        return ToolOutcome(ToolResultPart(call_id=call.call_id, content=body), ref)


def real_profile(app="gpt-5-4", base_url=None):
    """The current version of a registry profile; its endpoint moved to ``base_url``."""
    loaded = ProfileSet.load(load_registry()).current(app)
    assert loaded is not None
    if base_url is None:
        return loaded
    entry = loaded.entry.model_copy(update={"base_url": base_url})
    return LoadedProfile(loaded.profile, entry, loaded.profile_hash)


async def setup_session(url, loaded=None, session_id="ses-test-1"):
    loaded = loaded or real_profile()
    conn = await psycopg.AsyncConnection.connect(url, autocommit=True)
    await register_profiles(conn, schema=SCHEMA, profiles=ProfileSet([loaded]))
    await create_caller(conn, schema=SCHEMA, caller_id="tester")
    session = await create_session(
        conn,
        schema=SCHEMA,
        session_id=session_id,
        caller_id="tester",
        user_id="u1",
        profile=loaded,
        manifest={"profile_hash": loaded.profile_hash},
    )
    return conn, session, loaded


async def queue(conn, session, text, run_options=None, request_id=None, loaded=None):
    loaded = loaded or real_profile()
    session = await get_session(conn, schema=SCHEMA, session_id=session.session_id)
    return await enqueue_turn(
        conn,
        schema=SCHEMA,
        session=session,
        caller_id="tester",
        message=user_text(text),
        request_id=request_id,
        run_options=run_options or {},
        provider=loaded.profile.provider,
        model=loaded.profile.model,
        key_label=None,
        max_calls=50,
    )


async def event_types(conn, session_id, invocation_id=None):
    events = await load_events(
        conn, schema=SCHEMA, session_id=session_id, invocation_id=invocation_id
    )
    return [e.type.value for e in events]


def responses_server(model="gpt-5.4"):
    """Scripted Responses API: each turn a search_catalog call, then a reply to its result."""
    app = FastAPI()
    app.state.requests = []
    usage = {
        "input_tokens": 100,
        "output_tokens": 20,
        "total_tokens": 120,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0},
    }

    @app.post("/responses")
    async def respond(request: Request):
        body = await request.json()
        app.state.requests.append(body)
        n = len(app.state.requests)
        items = body.get("input") or []
        last = items[-1] if items else None
        if isinstance(last, dict) and last.get("type") == "function_call_output":
            output = [
                {
                    "type": "message",
                    "id": f"m_{n}",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {"type": "output_text", "text": "I recommend P1.", "annotations": []}
                    ],
                }
            ]
        else:
            output = [
                {
                    "type": "function_call",
                    "id": f"fc_{n}",
                    "call_id": f"call_{n}",
                    "name": "search_catalog",
                    "arguments": json.dumps(ARGS),
                    "status": "completed",
                }
            ]
        return {
            "id": f"r{n}",
            "object": "response",
            "status": "completed",
            "model": model,
            "output": output,
            "usage": usage,
        }

    return app
