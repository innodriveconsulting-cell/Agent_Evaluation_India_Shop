"""The registry database: schema ``exp_v0``, connections and migrations.

Migrations are ``experiment/sql/exp_v0/NNNN_*.sql``, applied in name order, each once, in its
own transaction; a ledger ``exp_v0.schema_migrations`` keeps each file's sha256 (LF line
endings) and an applied file whose content changed stops the run (agent-lc's rules).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path
from typing import Any, Final

import psycopg

SCHEMA: Final = "exp_v0"
URL_ENV: Final = "EXP_DATABASE_URL"
MIGRATE_URL_ENV: Final = "EXP_MIGRATE_DATABASE_URL"
SQL_ROOT: Final = Path(__file__).resolve().parents[2] / "sql"  # experiment/sql
CONNECT_TRIES: Final = 4  # Neon may take a few seconds to wake

_FILE: Final = re.compile(r"^[0-9]{4}_[a-z0-9_]+\.sql$")
_LEDGER: Final = f"""
CREATE SCHEMA IF NOT EXISTS {SCHEMA};
CREATE TABLE IF NOT EXISTS {SCHEMA}.schema_migrations (
    version    TEXT PRIMARY KEY,
    sha256     TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
)"""


class MigrationError(RuntimeError):
    """A migration file is malformed or changed after it was applied."""


def redact(url: str) -> str:
    """The URL without its password."""
    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1:***@", url)


async def connect(url: str) -> psycopg.AsyncConnection[Any]:
    """An autocommit connection, retried while the server wakes (errors never show the URL)."""
    delay = 1.0
    for attempt in range(1, CONNECT_TRIES + 1):
        try:
            return await psycopg.AsyncConnection.connect(url, autocommit=True)
        except psycopg.OperationalError as exc:
            if attempt == CONNECT_TRIES:
                raise psycopg.OperationalError(
                    f"cannot connect to {redact(url)}: {redact(str(exc))}"
                ) from None
            await asyncio.sleep(delay)
            delay *= 2
    raise AssertionError("unreachable")


def migration_files(root: Path = SQL_ROOT) -> list[Path]:
    """The schema's migration files in name order."""
    found = sorted((root / SCHEMA).glob("*.sql"))
    bad = [p.name for p in found if not _FILE.match(p.name)]
    if bad:
        raise MigrationError(f"badly named migration files: {', '.join(bad)}")
    return found


async def migrate(conn: psycopg.AsyncConnection[Any], root: Path = SQL_ROOT) -> list[str]:
    """Apply pending files; return the versions applied (empty when up to date)."""
    await conn.execute(_LEDGER)
    cur = await conn.execute(f"SELECT version, sha256 FROM {SCHEMA}.schema_migrations")
    applied = {str(v): str(h) for v, h in await cur.fetchall()}
    done: list[str] = []
    for path in migration_files(root):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if path.stem in applied:
            if applied[path.stem] != digest:
                raise MigrationError(f"{path.name} changed after it was applied")
            continue
        async with conn.transaction():
            await conn.execute(text)  # a trusted file from the repo
            await conn.execute(
                f"INSERT INTO {SCHEMA}.schema_migrations (version, sha256) VALUES (%s, %s)",
                (path.stem, digest),
            )
        done.append(path.stem)
    return done
