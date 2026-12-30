# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/db.py
"""Schema names and SQL templates for the backend's own schema (default ``agent_lc_v1``).

SQL names the schema through an ``{agent}`` token, filled in after the name is checked
(the Neon pooler allows no per-connection ``search_path``). Connections use
``common.db.connect``, which retries while Neon wakes up and redacts errors.
"""

from __future__ import annotations

import re
from typing import Any, Final

import psycopg

from agent_lc.common.db import connect as _connect

SCHEMA_DEFAULT: Final = "agent_lc_v1"
URL_ENV: Final = "AGENT_DATABASE_URL"
MIGRATE_URL_ENV: Final = "AGENT_MIGRATE_DATABASE_URL"
_NAME: Final = re.compile(r"agent(?:_[a-z]+)?_v[0-9]+")


class SchemaNameError(ValueError):
    """A schema name that is not ``agent_v<digits>`` (or ``agent_<name>_v<digits>``)."""


def validate_schema(name: str) -> str:
    """Return ``name`` if it is a valid backend schema name."""
    if not _NAME.fullmatch(name):
        raise SchemaNameError(f"schema {name!r} must match agent_v<digits>")
    return name


def sql_for(template: str, schema: str) -> str:
    """The template with ``{agent}`` replaced by the (checked) schema name."""
    return template.replace("{agent}", validate_schema(schema))


async def connect(url: str) -> psycopg.AsyncConnection[Any]:
    """An autocommit connection (``common.db.connect``)."""
    return await _connect(url)
