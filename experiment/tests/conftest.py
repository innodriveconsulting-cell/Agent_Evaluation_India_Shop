import asyncio
import os
import secrets
import sys
from collections.abc import Coroutine, Iterator
from typing import Any

import psycopg
import pytest

ADMIN_URL = os.environ.get("EXP_TEST_DATABASE_URL", "")


def arun[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine (selector loop on Windows: psycopg's async mode needs it)."""
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    return asyncio.run(coro, loop_factory=factory)


@pytest.fixture
def db_url() -> Iterator[str]:
    """A fresh local database (never Neon) with exp_v0 migrated, dropped afterwards."""
    if not ADMIN_URL:
        pytest.skip("EXP_TEST_DATABASE_URL is not set")
    assert "neon" not in ADMIN_URL, "tests never run against Neon"
    name = f"exp_test_{secrets.token_hex(4)}"
    base = ADMIN_URL.rpartition("/")[0]
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    url = f"{base}/{name}"

    async def setup() -> None:
        from exp_server.db import connect, migrate

        conn = await connect(url)
        try:
            await migrate(conn)
        finally:
            await conn.close()

    arun(setup())
    try:
        yield url
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                (name,),
            )
            conn.execute(f"DROP DATABASE IF EXISTS {name}")
