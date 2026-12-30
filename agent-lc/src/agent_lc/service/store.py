# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/store.py
"""Callers, profiles and sessions in the backend schema (written by the API).

- A caller key is 32 random bytes, shown once; only its sha256 is stored.
- Profiles are registered at start-up, append only; a stored hash whose profile differs
  from the file on disk stops the start (a profile is never edited after use).
- A session pins the app's current profile at creation and records the version manifest
  in its ``session_created`` event (seq 0).
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from pydantic import JsonValue

from agent_lc.common.canonical import dumps
from agent_lc.service.db import sql_for
from agent_lc.service.events import AgentEvent, Author, EventType, SessionCreatedPayload
from agent_lc.service.profiles import LoadedProfile, ProfileError, ProfileSet
from agent_lc.service.recorder import Clock, Recorder, utc_now


def key_sha256(key: str) -> str:
    """The stored form of a caller key."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


async def create_caller(
    conn: psycopg.AsyncConnection[Any], *, schema: str, caller_id: str, note: str | None = None
) -> str:
    """Create a caller and return its key (the only time the key is available)."""
    key = secrets.token_urlsafe(32)
    await conn.execute(
        sql_for(
            "INSERT INTO {agent}.callers (caller_id, key_sha256, note) VALUES (%s, %s, %s)", schema
        ),
        (caller_id, key_sha256(key), note),
    )
    return key


async def caller_for_key(
    conn: psycopg.AsyncConnection[Any], *, schema: str, key: str
) -> str | None:
    """The caller id of a valid, unrevoked key, or None."""
    cur = await conn.execute(
        sql_for(
            "SELECT caller_id FROM {agent}.callers WHERE key_sha256 = %s AND revoked_at IS NULL",
            schema,
        ),
        (key_sha256(key),),
    )
    row = await cur.fetchone()
    return str(row[0]) if row else None


_INSERT_PROFILE = """
INSERT INTO {agent}.agent_profiles (profile_hash, app, version, profile, registry_entry)
VALUES (%s, %s, %s, %s::jsonb, %s::jsonb) ON CONFLICT DO NOTHING"""
_STORED_PROFILE = """
SELECT profile_hash FROM {agent}.agent_profiles WHERE app = %s AND version = %s"""


async def register_profiles(
    conn: psycopg.AsyncConnection[Any], *, schema: str, profiles: ProfileSet
) -> None:
    """Store new profiles; refuse a profile version whose stored hash differs."""
    for loaded in profiles.all():
        p = loaded.profile
        await conn.execute(
            sql_for(_INSERT_PROFILE, schema),
            (
                loaded.profile_hash,
                p.app,
                p.version,
                dumps(p.model_dump(mode="json")),
                dumps(loaded.registry_fields),
            ),
        )
        cur = await conn.execute(sql_for(_STORED_PROFILE, schema), (p.app, p.version))
        row = await cur.fetchone()
        if row is None or row[0] != loaded.profile_hash:
            raise ProfileError(
                f"profile {p.ref} changed after it was used (stored {row[0] if row else None}, "
                f"file {loaded.profile_hash}); make a new version instead"
            )


@dataclass(frozen=True)
class SessionRow:
    """A session as stored."""

    session_id: str
    caller_id: str
    app: str
    user_id: str
    profile_hash: str
    state: dict[str, Any]
    manifest: dict[str, Any]
    next_seq: int
    turns: int
    created_at: datetime


_SESSION_COLUMNS = (
    "session_id, caller_id, app, user_id, profile_hash, state, manifest, next_seq, turns, "
    "created_at"
)


def _session(row: Any) -> SessionRow:
    return SessionRow(
        str(row[0]),
        str(row[1]),
        str(row[2]),
        str(row[3]),
        str(row[4]),
        dict(row[5]),
        dict(row[6]),
        int(row[7]),
        int(row[8]),
        row[9],
    )


async def get_session(
    conn: psycopg.AsyncConnection[Any], *, schema: str, session_id: str, lock: bool = False
) -> SessionRow | None:
    """A session, or None. ``lock`` takes a row lock (inside a transaction)."""
    sql = f"SELECT {_SESSION_COLUMNS} FROM {{agent}}.sessions WHERE session_id = %s"
    cur = await conn.execute(sql_for(sql + (" FOR UPDATE" if lock else ""), schema), (session_id,))
    row = await cur.fetchone()
    return _session(row) if row else None


async def list_sessions(
    conn: psycopg.AsyncConnection[Any],
    *,
    schema: str,
    caller_id: str,
    app: str,
    user_id: str,
    limit: int,
    after: str | None,
) -> list[SessionRow]:
    """The caller's sessions of one user and app, oldest first, after a cursor."""
    sql = (
        f"SELECT {_SESSION_COLUMNS} FROM {{agent}}.sessions WHERE caller_id = %s AND app = %s "
        "AND user_id = %s AND (%s::text IS NULL OR session_id > %s) ORDER BY session_id LIMIT %s"
    )
    cur = await conn.execute(sql_for(sql, schema), (caller_id, app, user_id, after, after, limit))
    return [_session(r) for r in await cur.fetchall()]


_INSERT_SESSION = """
INSERT INTO {agent}.sessions (session_id, caller_id, app, user_id, profile_hash, state, manifest)
VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb) ON CONFLICT (session_id) DO NOTHING
RETURNING session_id"""


class SessionExistsError(Exception):
    """A session with this id already exists."""


async def create_session(
    conn: psycopg.AsyncConnection[Any],
    *,
    schema: str,
    session_id: str,
    caller_id: str,
    user_id: str,
    profile: LoadedProfile,
    manifest: dict[str, JsonValue],
    state: dict[str, JsonValue] | None = None,
    clock: Clock = utc_now,
) -> SessionRow:
    """Create a session and its ``session_created`` event in one transaction.

    Raises:
        SessionExistsError: The id is taken.
    """
    app = profile.profile.app
    async with conn.transaction():
        cur = await conn.execute(
            sql_for(_INSERT_SESSION, schema),
            (
                session_id,
                caller_id,
                app,
                user_id,
                profile.profile_hash,
                dumps(state or {}),
                dumps(manifest),
            ),
        )
        if await cur.fetchone() is None:
            raise SessionExistsError(session_id)
        rec = Recorder(conn, schema=schema, session_id=session_id, next_seq=0, clock=clock)
        payload = SessionCreatedPayload(
            caller_id=caller_id,
            app=app,
            user_id=user_id,
            profile_hash=profile.profile_hash,
            manifest=manifest,
        )
        await rec.emit(
            EventType.SESSION_CREATED,
            payload,
            invocation_id=None,
            turn=0,
            step=0,
            author=Author.SYSTEM,
        )
    row = await get_session(conn, schema=schema, session_id=session_id)
    assert row is not None
    return row


async def load_events(
    conn: psycopg.AsyncConnection[Any],
    *,
    schema: str,
    session_id: str,
    after_seq: int = -1,
    invocation_id: str | None = None,
    limit: int | None = None,
) -> list[AgentEvent]:
    """A session's events in order (optionally after a seq, of one invocation, limited)."""
    sql = (
        "SELECT session_id, seq, event_id, invocation_id, turn_no, step_no, author, type, ts, "
        "payload, raw_ref FROM {agent}.events WHERE session_id = %s AND seq > %s "
        "AND (%s::text IS NULL OR invocation_id = %s) ORDER BY seq"
    )
    params: list[Any] = [session_id, after_seq, invocation_id, invocation_id]
    if limit is not None:
        sql += " LIMIT %s"
        params.append(limit)
    cur = await conn.execute(sql_for(sql, schema), params)
    return [
        AgentEvent(
            session_id=r[0],
            seq=r[1],
            event_id=r[2],
            invocation_id=r[3],
            turn_no=r[4],
            step_no=r[5],
            author=Author(r[6]),
            type=EventType(r[7]),
            ts=r[8],
            payload=r[9],
            raw_ref=r[10],
        )
        for r in await cur.fetchall()
    ]


@dataclass(frozen=True)
class InvocationRow:
    """An invocation as stored."""

    invocation_id: str
    session_id: str
    turn_no: int
    status: str | None
    status_reason: str | None
    last_finish_reason: str | None
    run_options: dict[str, Any]
    steps: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cost_usd: float | None
    started_at: datetime | None
    ended_at: datetime | None


async def list_invocations(
    conn: psycopg.AsyncConnection[Any], *, schema: str, session_id: str
) -> list[InvocationRow]:
    """A session's invocations by turn."""
    cur = await conn.execute(
        sql_for(
            "SELECT invocation_id, session_id, turn_no, status, status_reason, "
            "last_finish_reason, run_options, steps, tool_calls, input_tokens, output_tokens, "
            "reasoning_tokens, cost_usd, started_at, ended_at "
            "FROM {agent}.invocations WHERE session_id = %s ORDER BY turn_no",
            schema,
        ),
        (session_id,),
    )
    return [
        InvocationRow(
            str(r[0]),
            str(r[1]),
            int(r[2]),
            r[3],
            r[4],
            r[5],
            dict(r[6]),
            int(r[7]),
            int(r[8]),
            int(r[9]),
            int(r[10]),
            int(r[11]),
            None if r[12] is None else float(r[12]),
            r[13],
            r[14],
        )
        for r in await cur.fetchall()
    ]
