# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/migrate.py
"""Apply ``agent-lc/sql/<schema>/NNNN_*.sql`` in name order, each once, in its own transaction.

The same rules as the harness runner (``harness/recorder/migrate.py``): a ledger
``<schema>.schema_migrations`` keeps each file's sha256 (line endings as LF); an applied
file whose content changed stops the run; a file may name only its own schema.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Final

import psycopg

from agent_lc.service.db import sql_for, validate_schema

SQL_ROOT: Final = Path(__file__).resolve().parents[3] / "sql"  # agent-lc/sql
_SCHEMA_NAME: Final = re.compile(r"\bagent(?:_[a-z]+)?_v[0-9]+\b")
_COMMENT: Final = re.compile(r"--[^\n]*")
_FILE: Final = re.compile(r"^[0-9]{4}_[a-z0-9_]+\.sql$")

_LEDGER = """
CREATE SCHEMA IF NOT EXISTS {agent};
CREATE TABLE IF NOT EXISTS {agent}.schema_migrations (
    version    TEXT PRIMARY KEY,
    sha256     TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
)"""


class MigrationError(RuntimeError):
    """A migration file is malformed, changed after it was applied, or names another schema."""


def file_body(path: Path) -> tuple[str, str]:
    """(text with LF line endings, its sha256)."""
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_file(name: str, text: str, schema: str) -> None:
    """Refuse a file that does not name ``schema`` or names another backend schema."""
    names = set(_SCHEMA_NAME.findall(_COMMENT.sub("", text)))
    if schema not in names:
        raise MigrationError(f"{name}: does not name {schema}")
    other = sorted(names - {schema})
    if other:
        raise MigrationError(f"{name}: names other schemas {', '.join(other)}")


def files(schema: str, root: Path = SQL_ROOT) -> list[Path]:
    """The schema's migration files in name order."""
    directory = root / validate_schema(schema)
    found = sorted(p for p in directory.glob("*.sql"))
    bad = [p.name for p in found if not _FILE.match(p.name)]
    if bad:
        raise MigrationError(f"badly named migration files: {', '.join(bad)}")
    return found


async def migrate(
    conn: psycopg.AsyncConnection[Any], *, schema: str, root: Path = SQL_ROOT
) -> list[str]:
    """Apply pending files; return the versions applied (empty when up to date)."""
    await conn.execute(sql_for(_LEDGER, schema))
    cur = await conn.execute(
        sql_for("SELECT version, sha256 FROM {agent}.schema_migrations", schema)
    )
    applied = {str(v): str(h) for v, h in await cur.fetchall()}
    done: list[str] = []
    for path in files(schema, root):
        version = path.stem
        text, digest = file_body(path)
        check_file(path.name, text, schema)
        if version in applied:
            if applied[version] != digest:
                raise MigrationError(f"{path.name} changed after it was applied")
            continue
        async with conn.transaction():
            await conn.execute(text)  # a trusted file from the repo
            await conn.execute(
                sql_for(
                    "INSERT INTO {agent}.schema_migrations (version, sha256) VALUES (%s, %s)",
                    schema,
                ),
                (version, digest),
            )
        done.append(version)
    return done
