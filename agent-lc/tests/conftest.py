import os
import secrets
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import psycopg  # noqa: E402

from agent_lc.__main__ import setup_checkpointer  # noqa: E402
from agent_lc.service.migrate import migrate  # noqa: E402

ADMIN_URL = os.environ.get("AGENT_TEST_DATABASE_URL", "")
# The real ucp-mcp (local, read-only, no spend) for the API, worker and golden tests.
MCP_URL = os.environ.get("AGENT_GOLDEN_MCP_URL", "")
needs_mcp = pytest.mark.skipif(not MCP_URL, reason="AGENT_GOLDEN_MCP_URL is not set")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def empty_db():
    """A fresh, empty local database (never Neon), dropped afterwards."""
    if not ADMIN_URL:
        pytest.skip("AGENT_TEST_DATABASE_URL is not set")
    assert "neon" not in ADMIN_URL, "tests never run against Neon"
    name = f"agent_lc_test_{secrets.token_hex(4)}"
    base = ADMIN_URL.rpartition("/")[0]
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    try:
        yield f"{base}/{name}"
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                (name,),
            )
            conn.execute(f"DROP DATABASE IF EXISTS {name}")


@pytest.fixture
async def db(empty_db):
    """A fresh local database with agent_lc_v1 and LangGraph's checkpointer tables."""
    async with await psycopg.AsyncConnection.connect(empty_db, autocommit=True) as conn:
        await migrate(conn, schema="agent_lc_v1")
    await setup_checkpointer(empty_db, "agent_lc_v1")
    return empty_db
