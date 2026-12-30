"""The LangGraph engine against a scripted Chat Completions server and fake tools."""

import json

import psycopg
import pytest
from fastapi import FastAPI, Request

from agent_lc.__main__ import setup_checkpointer
from agent_lc.common.prices import load_prices
from agent_lc.common.registry import load_registry
from agent_lc.engine import LangGraphEngine, error_class_for_status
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


def chat_answer(message, finish, prompt=100, completion=20, reasoning=5):
    return {
        "id": "c1",
        "object": "chat.completion",
        "model": "glm5.3",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "completion_tokens_details": {"reasoning_tokens": reasoning},
        },
    }


def fake_chat(answers):
    app = FastAPI()
    app.state.requests = []

    @app.post("/chat/completions")
    async def complete(request: Request):
        app.state.requests.append(await request.json())
        return answers.pop(0)

    return app


TOOL_CALL = {
    "role": "assistant",
    "content": None,
    "reasoning_content": "search first",
    "tool_calls": [
        {
            "id": "call-1",
            "type": "function",
            "function": {"name": "search_catalog", "arguments": json.dumps({"meta": {}})},
        }
    ],
}
REPLY = {"role": "assistant", "content": "Shirt P1 is a good pick.", "reasoning_content": "done"}


def loaded_for(url, reasoning_replay=False):
    entry = load_registry().get("glm5.3-chat").model_copy(update={"base_url": url})
    profile = Profile(
        app="glm-5-3",
        version="9.0.0",
        provider="sarvam",
        model="glm5.3-chat",
        params={"temperature": 1.0, "max_output_tokens": 16384, "extra": {"top_p": 0.95}},
        reasoning_replay=reasoning_replay,
    )
    return LoadedProfile(profile, entry, profile_hash(profile, entry))


async def run_lc(conn, session_id, job, loaded, tools, url=None):
    session = await get_session(conn, schema=SCHEMA, session_id=session_id)
    engine = LangGraphEngine(
        parser=make_parser(loaded.entry, env={"SARVAM_API_KEY": "test"}),
        tools=tools,
        recorder=Recorder(conn, schema=SCHEMA, session_id=session_id, next_seq=session.next_seq),
        loaded=loaded,
        facts=ModelFacts(context_window_tokens=100000),
        prices=load_prices(),
        price_table_sha256="p",
        scaffold=NeutralToolLoop("neutral-tool-loop@0.1.1"),
        key_label=None,
        checkpointer_url=url or DB_URL[0],
    )
    job = await get_job(conn, schema=SCHEMA, job_id=job.job_id)
    return await engine.run(job)


DB_URL: list[str] = [""]


@pytest.fixture
async def db(empty_db):
    conn = await psycopg.AsyncConnection.connect(empty_db, autocommit=True)
    try:
        await migrate(conn, schema=SCHEMA)
    finally:
        await conn.close()
    await setup_checkpointer(empty_db, SCHEMA)
    DB_URL[0] = empty_db
    return empty_db


@pytest.mark.anyio
async def test_tool_loop_is_recorded_as_the_native_events(db):
    app = fake_chat([chat_answer(TOOL_CALL, "tool_calls"), chat_answer(REPLY, "stop")])
    with serving(app) as url:
        loaded = loaded_for(url)
        conn, session, _ = await setup_session(db, loaded)
        job = await queue(conn, session, "a white shirt", {"max_model_calls": 5})
        tools = FakeTools()
        result = await run_lc(conn, session.session_id, job, loaded, tools)
    assert result.status is InvocationStatus.COMPLETED
    assert result.steps == 2 and result.reply == "Shirt P1 is a good pick."
    assert [c.call_id for c in tools.calls] == ["call-1"]
    types = await event_types(conn, session.session_id)
    assert types == [
        "session_created",
        "user_message",
        "model_call",
        "tool_call",
        "tool_result",
        "model_call",
        "agent_message",
        "invocation_end",
    ]
    first, second = app.state.requests
    assert first["temperature"] == 1.0 and first["top_p"] == 0.95
    assert first["max_completion_tokens"] == 16384  # LangChain's name; Sarvam honours it
    assistant = [m for m in second["messages"] if m["role"] == "assistant"]
    assert assistant and "reasoning_content" not in assistant[0]  # ChatOpenAI drops it
    cur = await conn.execute(
        "SELECT count(*), sum((payload->>'cost_usd')::numeric) FROM agent_lc_v1.x_events "
        "WHERE session_id = %s AND type = 'model_call'",
        (session.session_id,),
    )
    calls, cost = await cur.fetchone()
    assert calls == 2 and cost > 0
    # the open model's reasoning_content is in the stored raw response, not copied anywhere
    cur = await conn.execute(
        "SELECT r.body, r.encoding FROM agent_lc_v1.x_events e JOIN agent_lc_v1.x_raw_payloads r "
        "ON r.ref = e.payload->>'raw_response_ref' WHERE e.session_id = %s "
        "AND e.type = 'model_call' ORDER BY e.seq LIMIT 1",
        (session.session_id,),
    )
    body, encoding = await cur.fetchone()
    answer = json.loads(read_raw(encoding, body))
    assert answer["choices"][0]["message"]["reasoning_content"] == "search first"
    cur = await conn.execute(
        "SELECT count(*) FROM agent_lc_v1.x_events WHERE payload::text LIKE '%search first%'"
    )
    assert (await cur.fetchone())[0] == 0
    await conn.close()


@pytest.mark.anyio
async def test_call_limit_ends_the_turn_as_step_limit(db):
    app = fake_chat([chat_answer(TOOL_CALL, "tool_calls")])
    with serving(app) as url:
        loaded = loaded_for(url)
        conn, session, _ = await setup_session(db, loaded)
        job = await queue(conn, session, "a white shirt", {"max_model_calls": 1})
        result = await run_lc(conn, session.session_id, job, loaded, FakeTools())
    assert result.status is InvocationStatus.STEP_LIMIT and result.steps == 1
    await conn.close()


@pytest.mark.anyio
async def test_context_overflow_from_the_provider(db):
    app = FastAPI()

    @app.post("/chat/completions")
    async def refuse():
        from fastapi.responses import JSONResponse

        return JSONResponse(
            {"error": {"message": "This model's maximum context length is 32768 tokens"}},
            status_code=400,
        )

    with serving(app) as url:
        loaded = loaded_for(url)
        conn, session, _ = await setup_session(db, loaded)
        job = await queue(conn, session, "a white shirt", {"max_model_calls": 3})
        result = await run_lc(conn, session.session_id, job, loaded, FakeTools())
    assert result.status is InvocationStatus.CONTEXT_OVERFLOW
    await conn.close()


@pytest.mark.anyio
async def test_second_turn_comes_from_langgraphs_checkpointer(db):
    answers = [
        chat_answer(TOOL_CALL, "tool_calls"),
        chat_answer(REPLY, "stop"),
        chat_answer({"role": "assistant", "content": "Shirt P2 is cheaper."}, "stop"),
    ]
    app = fake_chat(answers)
    with serving(app) as url:
        loaded = loaded_for(url)
        conn, session, _ = await setup_session(db, loaded)
        first = await queue(conn, session, "a white shirt", {"max_model_calls": 5})
        await run_lc(conn, session.session_id, first, loaded, FakeTools())
        second = await queue(conn, session, "anything cheaper?", {"max_model_calls": 5})
        result = await run_lc(conn, session.session_id, second, loaded, FakeTools())
    assert result.status is InvocationStatus.COMPLETED
    roles = [m["role"] for m in app.state.requests[-1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]
    assistant = [m for m in app.state.requests[-1]["messages"] if m["role"] == "assistant"]
    assert all("reasoning_content" not in m for m in assistant)  # LangChain sends none back
    # the stored raw request of the last call is exactly what the provider received
    cur = await conn.execute(
        "SELECT r.body, r.encoding FROM agent_lc_v1.x_events e JOIN agent_lc_v1.x_raw_payloads r "
        "ON r.ref = e.payload->>'raw_request_ref' WHERE e.session_id = %s "
        "AND e.type = 'model_call' ORDER BY e.seq DESC LIMIT 1",
        (session.session_id,),
    )
    body, encoding = await cur.fetchone()
    assert json.loads(read_raw(encoding, body)) == app.state.requests[-1]
    cur = await conn.execute(
        "SELECT count(*) FROM agent_lc_v1.checkpoints WHERE thread_id = %s", (session.session_id,)
    )
    assert (await cur.fetchone())[0] > 0
    await conn.close()


@pytest.mark.anyio
async def test_long_turn_ends_at_the_call_limit_not_langgraphs_recursion_limit(db):
    calls = []
    for i in range(12):
        message = json.loads(json.dumps(TOOL_CALL))
        message["tool_calls"][0]["id"] = f"call-{i}"
        calls.append(chat_answer(message, "tool_calls"))
    app = fake_chat(calls)
    with serving(app) as url:
        loaded = loaded_for(url)
        conn, session, _ = await setup_session(db, loaded)
        job = await queue(conn, session, "a white shirt", {"max_model_calls": 10})
        result = await run_lc(conn, session.session_id, job, loaded, FakeTools())
    assert result.status is InvocationStatus.STEP_LIMIT and result.steps == 10
    await conn.close()


@pytest.mark.anyio
async def test_reasoning_replay_sends_reasoning_content_back(db):
    """reasoning_replay: each answer's reasoning_content goes back with that answer, in this
    turn's next request and in the next turn's (LangGraph's checkpointer keeps it)."""
    app = fake_chat(
        [
            chat_answer(TOOL_CALL, "tool_calls"),
            chat_answer(REPLY, "stop"),
            chat_answer({"role": "assistant", "content": "Cheaper: P2."}, "stop"),
        ]
    )
    with serving(app) as url:
        loaded = loaded_for(url, reasoning_replay=True)
        conn, session, _ = await setup_session(db, loaded)
        job = await queue(conn, session, "a white shirt", {"max_model_calls": 5})
        result = await run_lc(conn, session.session_id, job, loaded, FakeTools())
        assert result.status is InvocationStatus.COMPLETED
        job = await queue(conn, session, "anything cheaper?", {"max_model_calls": 5})
        result = await run_lc(conn, session.session_id, job, loaded, FakeTools())
    assert result.status is InvocationStatus.COMPLETED
    _first, second, third = app.state.requests
    sent = [m.get("reasoning_content") for m in second["messages"] if m["role"] == "assistant"]
    assert sent == ["search first"]
    sent = [m.get("reasoning_content") for m in third["messages"] if m["role"] == "assistant"]
    assert sent == ["search first", "done"]
    assert "reasoning_content" not in json.dumps(_first)  # nothing to send on the first call
    await conn.close()


def bare_engine(last_error):
    """An engine object for ``_failed`` only: no model, no database."""
    engine = LangGraphEngine.__new__(LangGraphEngine)
    engine._last_error = last_error
    engine.errors = []

    async def record(kind, infra, error_class, message):
        engine.errors.append((kind, infra, error_class))

    engine._error = record
    return engine


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("last_error", "exc", "status", "error"),
    [
        ("rate_limit", RuntimeError("any SDK"), "infra_error", ("model_call", True, "rate_limit")),
        ("server_error", RuntimeError("x"), "infra_error", ("model_call", True, "server_error")),
        ("context_overflow", RuntimeError("x"), "context_overflow",
         ("model_call", False, "context_overflow")),
        ("bad_request", RuntimeError("x"), "error", ("model_call", False, "bad_request")),
        (None, TimeoutError("read"), "infra_error", ("model_call", True, "timeout")),
        (None, ConnectionError("reset"), "infra_error", ("model_call", True, "network")),
        (None, ValueError("bug"), "error", ("engine", False, "engine_error")),
    ],
)  # fmt: skip
async def test_failed_turns_are_classed_the_same_for_every_sdk(last_error, exc, status, error):
    engine = bare_engine(last_error)
    result, _reason = await engine._failed(exc)
    assert result.value == status
    assert engine.errors == [error]


def test_error_classes():
    assert error_class_for_status(400, "maximum context length") == "context_overflow"
    assert error_class_for_status(429, "") == "rate_limit"
    assert error_class_for_status(503, "") == "server_error"
    assert error_class_for_status(400, "bad field") == "bad_request"
