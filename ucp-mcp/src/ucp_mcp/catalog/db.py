"""Read-only Postgres access (Neon pooled endpoint).

Three layers keep the catalog read-only: the ``ucp_mcp_ro`` role has SELECT only, its sessions
default to read-only transactions, and every transaction here is opened read-only.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any, TypeVar

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from ..logging_setup import log_event, redact

Row = dict[str, Any]
Statement = tuple[sql.Composed, dict[str, Any]]

CONNECT_ATTEMPTS = 5
CONNECT_BACKOFF_S = 2.0
QUERY_ATTEMPTS = 5  # reads are idempotent: retrying a dropped connection cannot change results
QUERY_BACKOFF_S = 1.0  # 1, 2, 4, 8 s between attempts
GET_CONNECTION_TIMEOUT_S = 10.0
MAX_IDLE_S = 120.0  # close idle connections before the Neon pooler drops them
T = TypeVar("T")


def _configure(conn: psycopg.Connection[Any]) -> None:
    conn.read_only = True


class Database:
    """A small pool of read-only connections."""

    def __init__(self, url: str, *, max_size: int = 4) -> None:
        self._url = url
        self._pool: ConnectionPool[psycopg.Connection[Row]] = ConnectionPool(
            url,
            min_size=1,
            max_size=max_size,
            kwargs={"prepare_threshold": None, "row_factory": dict_row},
            configure=_configure,
            check=ConnectionPool.check_connection,
            max_idle=MAX_IDLE_S,
            open=False,
        )

    def open(self) -> None:
        """Open the pool, retrying while a suspended Neon compute wakes up."""
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            try:
                self._pool.open(wait=True, timeout=30)
                return
            except Exception as exc:  # noqa: BLE001 (driver errors vary; message is redacted)
                log_event("db_connect_retry", attempt=attempt, error=self.redact(str(exc)))
                if attempt == CONNECT_ATTEMPTS:
                    raise SystemExit("could not connect to the database") from None
                time.sleep(CONNECT_BACKOFF_S * attempt)

    def close(self) -> None:
        """Close the pool."""
        self._pool.close()

    def redact(self, text: str) -> str:
        """Strip the connection string from text."""
        return redact(text, self._url)

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Row]]:
        """Borrow a connection; the caller's statements run in one read-only transaction."""
        with self._pool.connection(timeout=GET_CONNECTION_TIMEOUT_S) as conn:
            yield conn

    def _retry(self, read: Callable[[psycopg.Connection[Row]], T]) -> T:
        """Run a read on a pooled connection, retrying when the connection was dropped."""
        for attempt in range(1, QUERY_ATTEMPTS + 1):
            try:
                with self.connection() as conn:
                    return read(conn)
            except psycopg.OperationalError as exc:  # includes psycopg_pool.PoolTimeout
                log_event("db_query_retry", attempt=attempt, error=self.redact(str(exc)))
                if attempt == QUERY_ATTEMPTS:
                    raise
                self._heal()
                time.sleep(QUERY_BACKOFF_S * 2 ** (attempt - 1))
        raise AssertionError("unreachable")

    def _heal(self) -> None:
        """Drop broken idle connections so the pool reconnects (e.g. after a network outage)."""
        try:
            self._pool.check()
        except Exception as exc:  # noqa: BLE001 (best effort; the next attempt reports errors)
            log_event("db_pool_check_failed", error=self.redact(str(exc)))

    def fetch_all(
        self, statement: sql.Composed, params: dict[str, Any] | None = None
    ) -> list[Row]:
        """Run one SELECT and return all rows."""
        return self._retry(lambda conn: conn.execute(statement, params or {}).fetchall())

    def fetch_many(self, statements: Sequence[Statement]) -> list[list[Row]]:
        """Run several SELECTs in one pipelined round trip and return each result."""

        def read(conn: psycopg.Connection[Row]) -> list[list[Row]]:
            with conn.transaction():
                with conn.pipeline():
                    cursors = [conn.execute(stmt, params) for stmt, params in statements]
                return [cur.fetchall() for cur in cursors]

        return self._retry(read)

    def stream(self, statement: sql.Composed, batch: int = 5000) -> Iterator[Row]:
        """Stream a large SELECT with a server-side cursor."""
        with (
            self.connection() as conn,
            conn.transaction(),
            conn.cursor(name="ucp_mcp_stream") as cur,
        ):
            cur.itersize = batch
            cur.execute(statement)
            yield from cur
