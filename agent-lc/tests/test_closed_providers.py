"""The LangGraph engine with each closed provider's LangChain class, against scripted servers."""

import json

import psycopg
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from agent_lc.__main__ import setup_checkpointer
from agent_lc.common.prices import load_prices
from agent_lc.common.registry import load_registry
from agent_lc.engine import LangGraphEngine
from agent_lc.parsers import make_parser
from agent_lc.service.events import InvocationStatus
from agent_lc.service.facts import ModelFacts
from agent_lc.service.migrate import migrate
from agent_lc.service.profiles import LoadedProfile, Profile, profile_hash
from agent_lc.service.queue import get_job
from agent_lc.service.rawdata import read_raw
from agent_lc.service.recorder import Recorder
from agent_lc.service.scaffold import NeutralToolLoop
from agent_lc.service.store import get_session
from fakes import SCHEMA, FakeTools, event_types, queue, setup_session
from servers import serving

ARGS = {"meta": {}, "catalog": {"query": "shirt"}}

OPENAI = [
    {
        "id": "r1",
        "object": "response",
        "status": "completed",
        "model": "gpt-6-luna",
        "output": [
            {
                "type": "reasoning",
                "id": "rs_1",
                "summary": [{"type": "summary_text", "text": "look"}],
            },
            {
                "type": "function_call",
                "id": "fc_1",
                "call_id": "call_1",
                "name": "search_catalog",
                "arguments": json.dumps(ARGS),
                "status": "completed",
            },
        ],
        "usage": {
            "input_tokens": 100,
            "output_tokens": 20,
            "total_tokens": 120,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 5},
        },
    },
    {
        "id": "r2",
        "object": "response",
        "status": "completed",
        "model": "gpt-6-luna",
        "output": [
            {
                "type": "message",
                "id": "m_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "Shirt P1.", "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 150,
            "output_tokens": 10,
            "total_tokens": 160,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    },
]
ANTHROPIC = [
    {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [
            {"type": "thinking", "thinking": "look", "signature": "sig"},
            {"type": "tool_use", "id": "tu_1", "name": "search_catalog", "input": ARGS},
        ],
        "stop_reason": "tool_use",
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    },
    {
        "id": "msg_2",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": "Shirt P1."}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 150, "output_tokens": 10},
    },
]
GEMINI = [
    {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [
                        {"text": "look", "thought": True},
                        {
                            "functionCall": {"name": "search_catalog", "args": ARGS},
                            "thoughtSignature": "c2ln",
                        },
                    ],
                },
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 100,
            "candidatesTokenCount": 20,
            "thoughtsTokenCount": 5,
            "totalTokenCount": 125,
        },
        "modelVersion": "gemini-3.6-flash",
    },
    {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": "Shirt P1."}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 150,
            "candidatesTokenCount": 10,
            "totalTokenCount": 160,
        },
        "modelVersion": "gemini-3.6-flash",
    },
]
CASES = {
    "openai": ("gpt-6-luna", "OPENAI_API_KEY", OPENAI, "responses"),
    "anthropic": ("claude-haiku-5-5", "ANTHROPIC_API_KEY", ANTHROPIC, "anthropic_messages"),
    "google": ("gemini-3.6-flash", "GOOGLE_API_KEY", GEMINI, "gemini_generate_content"),
}


def scripted(answers):
    app = FastAPI()
    app.state.requests = []

    @app.post("/{path:path}")
    async def answer(path: str, request: Request):
        app.state.requests.append((path, await request.json()))
        reply = answers.pop(0)
        if isinstance(reply, tuple):  # (HTTP status, error body)
            return JSONResponse(reply[1], status_code=reply[0])
        return reply

    return app


@pytest.fixture
async def db(empty_db):
    conn = await psycopg.AsyncConnection.connect(empty_db, autocommit=True)
    try:
        await migrate(conn, schema=SCHEMA)
    finally:
        await conn.close()
    await setup_checkpointer(empty_db, SCHEMA)
    return empty_db


async def run_turn(db, provider, monkeypatch, tool_schema="langchain", tools=None, answers=None):
    """One scripted turn; returns the result, the open connection, the session, the requests."""
    model, key_var, default, _ = CASES[provider]
    monkeypatch.setenv(key_var, "test-key")
    app = scripted([json.loads(json.dumps(a)) for a in default] if answers is None else answers)
    with serving(app) as url:
        entry = load_registry().get(model).model_copy(update={"base_url": url})
        profile = Profile(
            app="x",
            version="9.0.0",
            provider=provider,
            model=model,
            params={"max_output_tokens": 16384},
            tool_schema=tool_schema,
        )
        loaded = LoadedProfile(profile, entry, profile_hash(profile, entry))
        conn, session, _ = await setup_session(db, loaded)
        job = await queue(conn, session, "a white shirt", {"max_model_calls": 5})
        sess = await get_session(conn, schema=SCHEMA, session_id=session.session_id)
        engine = LangGraphEngine(
            parser=make_parser(entry, env={key_var: "test-key"}),
            tools=tools or FakeTools(),
            recorder=Recorder(
                conn, schema=SCHEMA, session_id=session.session_id, next_seq=sess.next_seq
            ),
            loaded=loaded,
            facts=ModelFacts(context_window_tokens=100000),
            prices=load_prices(),
            price_table_sha256="p",
            scaffold=NeutralToolLoop("neutral-tool-loop@0.1.1"),
            key_label=key_var,
            checkpointer_url=db,
        )
        job = await get_job(conn, schema=SCHEMA, job_id=job.job_id)
        result = await engine.run(job)
    return result, conn, session, app.state.requests


# Where each provider's reasoning text sits in its raw response, and the request field that
# makes it visible (the only setting sent besides the output budget).
REASONING = {
    "openai": ('"summary":[{"type":"summary_text","text":"look"}]', "reasoning"),
    "anthropic": ('"thinking":"look"', "thinking"),
    "google": ('"text":"look","thought":true', "include_thoughts"),  # the SDK's spelling
}


@pytest.mark.anyio
@pytest.mark.parametrize("provider", list(CASES))
async def test_closed_provider_turn(db, provider, monkeypatch):
    marker, visibility = REASONING[provider]
    result, conn, session, requests = await run_turn(db, provider, monkeypatch)
    assert result.status is InvocationStatus.COMPLETED, result
    assert result.steps == 2 and result.reply == "Shirt P1."
    types = await event_types(conn, session.session_id)
    assert types[1:] == [
        "user_message",
        "model_call",
        "tool_call",
        "tool_result",
        "model_call",
        "agent_message",
        "invocation_end",
    ]
    cur = await conn.execute(
        "SELECT e.payload, r.body, r.encoding FROM agent_lc_v1.x_events e "
        "JOIN agent_lc_v1.x_raw_payloads r ON r.ref = e.payload->>'raw_response_ref' "
        "WHERE e.session_id = %s AND e.type = 'model_call' ORDER BY e.seq",
        (session.session_id,),
    )
    rows = await cur.fetchall()
    assert len(rows) == 2 and all(p["cost_usd"] is not None for p, _b, _e in rows)
    first = read_raw(rows[0][2], rows[0][1]).decode().replace(" ", "")
    assert marker in first  # the reasoning text is in the stored raw response
    cur = await conn.execute(
        "SELECT count(*) FROM agent_lc_v1.x_events WHERE session_id = %s "
        "AND payload::text LIKE '%%look%%'",
        (session.session_id,),
    )
    assert (await cur.fetchone())[0] == 0  # and nowhere else
    sent = requests[0][1]
    assert visibility in json.dumps(sent) and "temperature" not in json.dumps(sent)
    await conn.close()


# A refused request (400, not retried by any SDK): every provider's failure is classed from the
# recorded answer, not only OpenAI's (before 0.4.0 Anthropic and Gemini fell through as engine
# errors, so their 429 and 5xx were never infra_error).
REFUSALS = {
    "openai": {"error": {"message": "bad field", "type": "invalid_request_error"}},
    "anthropic": {"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}},
    "google": {"error": {"code": 400, "message": "bad field", "status": "INVALID_ARGUMENT"}},
}


@pytest.mark.anyio
@pytest.mark.parametrize("provider", list(CASES))
async def test_refused_call_is_classed_for_every_provider(db, provider, monkeypatch):
    result, conn, session, _ = await run_turn(
        db, provider, monkeypatch, answers=[(400, REFUSALS[provider])]
    )
    assert result.status is InvocationStatus.ERROR
    assert result.reason == "model call: bad_request", result
    cur = await conn.execute(
        "SELECT payload FROM agent_lc_v1.x_events WHERE session_id = %s AND type = 'error'",
        (session.session_id,),
    )
    (error,) = [row[0] for row in await cur.fetchall()]
    assert error["kind"] == "model_call" and error["error_class"] == "bad_request"
    await conn.close()
