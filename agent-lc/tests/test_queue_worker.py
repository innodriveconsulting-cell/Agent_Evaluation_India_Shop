"""Queue, worker, limits and recovery (first copied from agent/tests/test_queue_worker.py).

The end-to-end worker test uses the real ucp-mcp and a scripted Responses endpoint.
"""

import asyncio
import json

import psycopg
import pytest

from agent_lc import BACKEND, BACKEND_VERSION
from agent_lc.common.registry import load_registry
from agent_lc.engine import LangGraphEngine
from agent_lc.service.config import Settings
from agent_lc.service.events import InvocationStatus
from agent_lc.service.profiles import ProfileSet
from agent_lc.service.queue import claim_turn, finish_turn, get_job, heartbeat, queue_stats
from agent_lc.service.runtime import Runtime
from agent_lc.service.store import create_session, list_invocations, load_events
from agent_lc.service.worker import Worker
from conftest import MCP_URL, needs_mcp
from fakes import SCHEMA, queue, real_profile, responses_server, setup_session
from servers import serving

pytestmark = pytest.mark.anyio


def runtime(db, **settings):
    return Runtime.load(
        Settings(database_url=db, **settings),
        backend=BACKEND,
        backend_version=BACKEND_VERSION,
        engine_class=LangGraphEngine,
    )


async def claim(conn, worker="w1", limits=None, key_check=None):
    return await claim_turn(
        conn,
        schema=SCHEMA,
        worker_id=worker,
        limits=limits or {},
        default_limit=5,
        key_check=key_check,
    )


async def test_turns_of_a_session_wait_in_line(db):
    conn, session, _ = await setup_session(db)
    first = await queue(conn, session, "one")
    second = await queue(conn, session, "two")
    assert second.queued_behind == first.job_id and second.turn_no == 2
    stats = await queue_stats(conn, schema=SCHEMA)
    assert stats.queued == 2 and stats.sessions_waiting == 1
    claimed = await claim(conn)
    assert claimed.job.job_id == first.job_id
    assert await claim(conn, "w2") is None  # the second turn waits for the first
    await finish_turn(conn, schema=SCHEMA, job_id=first.job_id, status=InvocationStatus.COMPLETED)
    assert (await claim(conn, "w2")).job.job_id == second.job_id


async def test_one_claimed_turn_per_session_is_enforced_by_the_index(db):
    conn, session, _ = await setup_session(db)
    a = await queue(conn, session, "one")
    b = await queue(conn, session, "two")
    await conn.execute(
        "UPDATE agent_lc_v1.turn_jobs SET status = 'claimed' WHERE job_id = %s", (a.job_id,)
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        await conn.execute(
            "UPDATE agent_lc_v1.turn_jobs SET status = 'claimed' WHERE job_id = %s", (b.job_id,)
        )


async def test_provider_limit_and_request_idempotency(db):
    conn, session, loaded = await setup_session(db)
    other = await create_session(
        conn,
        schema=SCHEMA,
        session_id="ses-test-2",
        caller_id="tester",
        user_id="u2",
        profile=loaded,
        manifest={},
    )
    a = await queue(conn, session, "one", request_id="r-1")
    again = await queue(conn, session, "one", request_id="r-1")
    assert again.job_id == a.job_id
    await queue(conn, other, "two")
    assert (await claim(conn, limits={"openai": 1})) is not None
    assert await claim(conn, "w2", limits={"openai": 1}) is None


async def test_blocked_key_ends_the_turn_as_budget_blocked(db):
    conn, session, _ = await setup_session(db)
    job = await queue(conn, session, "one")

    async def all_blocked(c):
        return [None]  # the test jobs carry no key label

    claimed = await claim(conn, key_check=all_blocked)
    assert claimed.blocked
    status = await Worker(runtime(db)).process(conn, claimed, "w1/0")
    assert status is InvocationStatus.BUDGET_BLOCKED
    events = await load_events(
        conn, schema=SCHEMA, session_id=session.session_id, invocation_id=job.invocation_id
    )
    assert [e.type.value for e in events] == ["user_message", "error", "invocation_end"]
    assert (await get_job(conn, schema=SCHEMA, job_id=job.job_id)).status == "done"


async def test_key_cap_sql_blocks_a_key_at_its_stop(db):
    conn, session, _ = await setup_session(db)
    await conn.execute(
        "INSERT INTO agent_lc_v1.api_keys (key_label, provider, cap_usd, stop_usd, counts_from) "
        "VALUES ('OPENAI_API_KEY', 'openai', 1, 0.5, now() - interval '1 day')"
    )
    worker = Worker(runtime(db))
    assert await worker.key_check(conn) == []
    job = await queue(conn, session, "one")

    async def spend(seq, cost):
        payload = {"key_label": "OPENAI_API_KEY", "status": "ok", "cost_usd": cost}
        await conn.execute(
            "INSERT INTO agent_lc_v1.events (session_id, seq, event_id, invocation_id, turn_no, "
            "step_no, author, type, ts, payload, content_sha256) VALUES "
            "(%s, %s, %s, %s, 1, 1, 'agent', 'model_call', now(), %s::jsonb, 'x')",
            (
                session.session_id,
                seq,
                f"{session.session_id}:{seq:06d}",
                job.invocation_id,
                json.dumps(payload),
            ),
        )

    await spend(10, 0.4)
    assert await worker.key_check(conn) == []  # 0.40 < 0.50
    await spend(11, 0.2)
    assert await worker.key_check(conn) == ["OPENAI_API_KEY"]  # 0.60 >= 0.50
    await conn.execute("UPDATE agent_lc_v1.api_keys SET stop_usd = 1, cap_usd = 1")
    assert await worker.key_check(conn) == []
    await spend(12, None)  # a call with no known price blocks the key
    assert await worker.key_check(conn) == ["OPENAI_API_KEY"]


async def test_lost_turn_is_closed_as_worker_lost(db):
    conn, session, _ = await setup_session(db)
    job = await queue(conn, session, "one")
    await claim(conn)
    await conn.execute("UPDATE agent_lc_v1.turn_jobs SET heartbeat_at = now() - interval '1 hour'")
    await Worker(runtime(db, stale_s=60)).recover(conn)
    assert (await get_job(conn, schema=SCHEMA, job_id=job.job_id)).status == "failed"
    [inv] = await list_invocations(conn, schema=SCHEMA, session_id=session.session_id)
    assert inv.status == "infra_error"


async def kill_other_connections(conn):
    """Close every other connection to this test database, as Neon does to idle ones."""
    await conn.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE datname = current_database() AND pid <> pg_backend_pid()"
    )


async def test_worker_survives_lost_connections_and_runs_the_next_turn(db):
    conn, session, _ = await setup_session(db)
    worker = Worker(runtime(db, poll_s=0.05, heartbeat_s=0.05), slots=1)

    async def all_blocked(c):
        return [None]  # every turn ends at once as budget_blocked: no model, no MCP needed

    worker.key_check = all_blocked
    task = asyncio.create_task(worker.run())
    try:
        await asyncio.sleep(0.5)  # the slot and the heartbeat hold their connections
        await kill_other_connections(conn)
        await asyncio.sleep(0.3)
        assert not task.done(), "the worker exited on a lost connection"
        job = await queue(conn, session, "after the drop")
        for _ in range(100):
            if (await get_job(conn, schema=SCHEMA, job_id=job.job_id)).status == "done":
                break
            await asyncio.sleep(0.1)
        [inv] = await list_invocations(conn, schema=SCHEMA, session_id=session.session_id)
        assert inv.status == "budget_blocked"  # claimed and closed on the new connection
    finally:
        worker.stop()
        await asyncio.wait_for(task, 10)


async def test_turn_interrupted_by_a_lost_connection_is_closed(db):
    conn, session, _ = await setup_session(db)
    job = await queue(conn, session, "one")
    claimed = await claim(conn, "w1/0")
    worker = Worker(runtime(db))
    dead = await psycopg.AsyncConnection.connect(db, autocommit=True)
    await dead.close()
    fresh = await worker.reconnect(dead)
    try:
        fresh = await worker.close_interrupted(fresh, claimed)
        assert (await get_job(conn, schema=SCHEMA, job_id=job.job_id)).status == "failed"
        [inv] = await list_invocations(conn, schema=SCHEMA, session_id=session.session_id)
        assert inv.status == "infra_error"
        events = await load_events(
            conn, schema=SCHEMA, session_id=session.session_id, invocation_id=job.invocation_id
        )
        error = next(e for e in events if e.type.value == "error")
        assert error.payload["error_class"] == "db_connection_lost"
    finally:
        await fresh.close()


@needs_mcp
async def test_worker_runs_turns_end_to_end_with_the_real_mcp(db, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("AGENT_DATABASE_URL", db)
    with serving(responses_server()) as base:
        loaded = real_profile("gpt-5-4", base)
        rt = Runtime.load(
            Settings(database_url=db, mcp_url=MCP_URL, slots=2, poll_s=0.05),
            profiles=ProfileSet([loaded]),
            backend=BACKEND,
            backend_version=BACKEND_VERSION,
            engine_class=LangGraphEngine,
        )
        conn, session, _ = await setup_session(db, loaded, session_id="ses-e2e")
        await queue(conn, session, "white shirt under 800", loaded=loaded)
        await queue(conn, session, "can you focus on Men's", loaded=loaded)
        assert await Worker(rt).run(exit_when_idle=True) >= 1
        await Worker(rt).run(exit_when_idle=True)  # the second turn waits for the first
    invocations = await list_invocations(conn, schema=SCHEMA, session_id="ses-e2e")
    assert [i.status for i in invocations] == ["completed", "completed"]
    assert [(i.steps, i.tool_calls) for i in invocations] == [(2, 1), (2, 1)]
    cur = await conn.execute(
        "SELECT payload->>'text' FROM agent_lc_v1.events "
        "WHERE session_id = 'ses-e2e' AND type = 'agent_message' ORDER BY seq"
    )
    assert [r[0] for r in await cur.fetchall()] == ["I recommend P1.", "I recommend P1."]
    cur = await conn.execute(
        "SELECT count(*) FROM agent_lc_v1.events WHERE session_id = 'ses-e2e' "
        "AND type = 'tool_result' AND NOT (payload->>'is_error')::boolean"
    )
    assert (await cur.fetchone())[0] == 2  # one real catalog search per turn


def test_profiles_load_for_the_runtime():
    assert ProfileSet.load(load_registry()).current("gpt-5-4")


async def test_long_waits_in_line_are_logged_once(db, caplog):
    conn, session, _ = await setup_session(db)
    await queue(conn, session, "one")
    await queue(conn, session, "two")
    await conn.execute("UPDATE agent_lc_v1.turn_jobs SET created_at = now() - interval '1 hour'")
    worker = Worker(runtime(db, scale_wait_s=30))
    with caplog.at_level("WARNING", logger="agent_lc.worker"):
        await worker.recover(conn)
        await worker.recover(conn)
    assert [r.message.split()[0] for r in caplog.records] == ["turn_waiting_behind"]


async def test_one_heartbeat_stamps_every_turn_of_the_worker(db):
    conn, session, loaded = await setup_session(db)
    other = await create_session(
        conn,
        schema=SCHEMA,
        session_id="ses-test-hb",
        caller_id="tester",
        user_id="u2",
        profile=loaded,
        manifest={},
    )
    await queue(conn, session, "one")
    await queue(conn, other, "two")
    await claim(conn, "w9/0")
    await claim(conn, "w9/1")
    await conn.execute("UPDATE agent_lc_v1.turn_jobs SET heartbeat_at = now() - interval '1 hour'")
    assert await heartbeat(conn, schema=SCHEMA, claimers=["w9/0", "w9/1"]) == 2
    cur = await conn.execute(
        "SELECT count(*) FROM agent_lc_v1.turn_jobs "
        "WHERE heartbeat_at > now() - interval '1 minute'"
    )
    assert (await cur.fetchone())[0] == 2
    assert await heartbeat(conn, schema=SCHEMA, claimers=["other/0"]) == 0
