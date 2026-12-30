"""``check-session``: a recorded turn passes, a damaged raw payload is found."""

import pytest

from agent_lc.check import check_session
from fakes import SCHEMA, FakeTools, queue, setup_session
from servers import serving
from test_engine import REPLY, TOOL_CALL, chat_answer, db, fake_chat, loaded_for, run_lc

__all__ = ["db"]  # the fixture, imported for pytest


@pytest.mark.anyio
async def test_a_recorded_turn_passes_and_a_damaged_body_is_found(db):
    app = fake_chat([chat_answer(TOOL_CALL, "tool_calls"), chat_answer(REPLY, "stop")])
    with serving(app) as url:
        loaded = loaded_for(url)
        conn, session, _ = await setup_session(db, loaded)
        job = await queue(conn, session, "a white shirt", {"max_model_calls": 5})
        await run_lc(conn, session.session_id, job, loaded, FakeTools())
    result = await check_session(conn, SCHEMA, session.session_id)
    assert result.problems == [], result.lines
    assert any("2 model calls, 1 tool calls" in line for line in result.lines)
    assert any("restore to their sha256: yes" in line for line in result.lines)
    # a tool call whose result is lost is found
    await conn.execute(
        f"UPDATE {SCHEMA}.events SET payload = jsonb_set(payload, '{{call_id}}', '\"lost\"') "
        "WHERE type = 'tool_result'"
    )
    lost = await check_session(conn, SCHEMA, session.session_id)
    assert any("has no result" in p for p in lost.problems), lost.problems

    await conn.execute(
        f"UPDATE {SCHEMA}.raw_payloads SET body = body || 'x' "
        "WHERE ref = (SELECT min(ref) FROM " + SCHEMA + ".raw_payloads WHERE encoding = 'utf-8')"
    )
    damaged = await check_session(conn, SCHEMA, session.session_id)
    assert any("do not match their sha256" in p for p in damaged.problems)
    assert (await check_session(conn, SCHEMA, "no-such-session")).problems == ["no such session"]
    await conn.close()
