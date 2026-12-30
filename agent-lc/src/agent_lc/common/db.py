# First copied on 2026-11-02 from harness/src/harness/db.py (commit 68cdd32).
"""Postgres connections (Neon): autocommit, retried while Neon wakes, errors redacted.

The connection string comes from the environment (``service/db.py`` names the variables),
never from code or files in the repo.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

import psycopg

from agent_lc.common.recorder.common import redact

CONNECT_ATTEMPTS: Final = 4
CONNECT_BACKOFF_S: Final = 2.0


class DatabaseConfigError(RuntimeError):
    """A connection could not be made."""


async def connect(url: str) -> psycopg.AsyncConnection[Any]:
    """Open an autocommit connection, retrying while Neon wakes from autosuspend.

    ``prepare_threshold=None`` is required behind the Neon pooler (PgBouncer).

    Raises:
        DatabaseConfigError: All attempts failed (message redacted).
    """
    last = ""
    for attempt in range(CONNECT_ATTEMPTS):
        try:
            return await psycopg.AsyncConnection.connect(
                url, autocommit=True, prepare_threshold=None
            )
        except psycopg.OperationalError as exc:
            last = redact(str(exc))
            if attempt + 1 < CONNECT_ATTEMPTS:
                await asyncio.sleep(CONNECT_BACKOFF_S * (attempt + 1))
    raise DatabaseConfigError(f"cannot connect to the database: {last}")
