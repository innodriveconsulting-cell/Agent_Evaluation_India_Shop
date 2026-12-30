import psycopg
import pytest

from agent_lc.__main__ import SQL_ROOT, setup_checkpointer
from agent_lc.service.migrate import SQL_ROOT as SERVICE_ROOT
from agent_lc.service.migrate import migrate

MIGRATIONS = ["0001_base", "0002_views"]
VIEWS = {"x_sessions", "x_invocations", "x_events", "x_raw_payloads", "x_spend"}
TABLES = {
    "callers",
    "agent_profiles",
    "api_keys",
    "sessions",
    "invocations",
    "turn_jobs",
    "raw_payloads",
    "events",
    "schema_migrations",
}


def test_the_service_migrates_agent_lc_sql():
    assert SERVICE_ROOT == SQL_ROOT
    assert [p.stem for p in sorted((SQL_ROOT / "agent_lc_v1").glob("*.sql"))] == MIGRATIONS


@pytest.mark.anyio
async def test_agent_lc_v1_migrates_with_no_projection_tables(empty_db):
    conn = await psycopg.AsyncConnection.connect(empty_db, autocommit=True)
    try:
        assert await migrate(conn, schema="agent_lc_v1") == MIGRATIONS
        assert await migrate(conn, schema="agent_lc_v1") == []
        cur = await conn.execute(
            "SELECT table_name FROM information_schema.views WHERE table_schema = 'agent_lc_v1'"
        )
        views = {n for (n,) in await cur.fetchall()}
        cur = await conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'agent_lc_v1' AND table_type = 'BASE TABLE'"
        )
        tables = {n for (n,) in await cur.fetchall()}
    finally:
        await conn.close()
    assert views == VIEWS
    assert tables == TABLES  # no model_calls, tool_calls or agent_messages copies


@pytest.mark.anyio
async def test_langgraph_creates_its_own_tables_in_the_backend_schema(empty_db):
    conn = await psycopg.AsyncConnection.connect(empty_db, autocommit=True)
    try:
        await migrate(conn, schema="agent_lc_v1")
        await setup_checkpointer(empty_db, "agent_lc_v1")
        cur = await conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'agent_lc_v1' AND table_name LIKE 'checkpoint%'"
        )
        tables = {n for (n,) in await cur.fetchall()}
    finally:
        await conn.close()
    assert {"checkpoints", "checkpoint_blobs", "checkpoint_writes"} <= tables
