# First copied on 2026-11-02 from agent/src/agent_server/recorder.py (commit 68cdd32); slimmed
# for agent-contract@2 the same day. agent-lc owns this file.
"""Writes one session's trajectory and raw bodies to the backend schema.

Rules:
- Raw first: a raw body is stored before anything parsed from it; it is keyed by its content
  hash (``raw:<session_id>:<sha256>``), so the same body in a session is stored once. Bodies
  of 1 KB or more are stored gzip-compressed (``rawdata``); the hash is the original's.
- One transaction per event: the event, the turn's start or end and the session's
  ``next_seq`` together, so a crash loses at most the event being written.
- Idempotent on ``(session_id, seq)``: re-writing an identical event is a no-op; a different
  event with the same key raises ValueError.
- Nothing derived from a raw body is written elsewhere; nothing in ``events`` or
  ``raw_payloads`` is ever updated or deleted.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import psycopg
from pydantic import BaseModel, JsonValue

from agent_lc.common.canonical import dumps, sha256_json
from agent_lc.common.recorder.common import raw_ref
from agent_lc.common.schemas.events import RawPayload
from agent_lc.service import rawdata
from agent_lc.service.db import sql_for
from agent_lc.service.events import AgentEvent, Author, EventType, InvocationEndPayload
from agent_lc.service.ids import event_id

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    """The current time in UTC."""
    return datetime.now(UTC)


def as_payload(value: BaseModel | dict[str, Any] | None) -> dict[str, JsonValue]:
    """A payload model or mapping as a JSON dict."""
    if value is None:
        return {}
    if isinstance(value, BaseModel):
        dumped = value.model_dump(mode="json")
        return dumped if isinstance(dumped, dict) else {}
    return dict(value)


def event_sha256(event: AgentEvent) -> str:
    """Hash of the canonical JSON of an event (detects conflicting rewrites)."""
    return sha256_json(event.model_dump(mode="json"))


_INSERT_RAW = """
INSERT INTO {agent}.raw_payloads (ref, session_id, sha256, source, content_type, encoding, body,
    raw_bytes)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (ref) DO NOTHING"""

_INSERT_EVENT = """
INSERT INTO {agent}.events (session_id, seq, event_id, invocation_id, turn_no, step_no, author,
    type, ts, payload, raw_ref, content_sha256)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
ON CONFLICT (session_id, seq) DO NOTHING RETURNING seq"""

_EXISTING = "SELECT content_sha256 FROM {agent}.events WHERE session_id = %s AND seq = %s"

_NEXT_SEQ = """
UPDATE {agent}.sessions SET next_seq = greatest(next_seq, %s), updated_at = now()
WHERE session_id = %s"""

_STARTED = """
UPDATE {agent}.invocations SET started_at = coalesce(started_at, %s) WHERE invocation_id = %s"""

_ENDED = """
UPDATE {agent}.invocations SET status = %s, status_reason = %s, last_finish_reason = %s,
    steps = %s, tool_calls = %s, input_tokens = %s, output_tokens = %s, reasoning_tokens = %s,
    cost_usd = %s, ended_at = %s
WHERE invocation_id = %s"""


class Recorder:
    """Writes the events of one session in order. Owns the sequence counter."""

    def __init__(
        self,
        conn: psycopg.AsyncConnection[Any],
        *,
        schema: str,
        session_id: str,
        next_seq: int,
        clock: Clock = utc_now,
    ) -> None:
        self.conn = conn
        self.schema = schema
        self.session_id = session_id
        self.next_seq = next_seq
        self.clock = clock

    def _sql(self, template: str) -> str:
        return sql_for(template, self.schema)

    async def store_raw(self, payload: RawPayload) -> str:
        """Store a raw body for this session (compressed when large); return its reference."""
        ref = raw_ref(self.session_id, payload)
        encoding, body, size = rawdata.encode(payload)
        await self.conn.execute(
            self._sql(_INSERT_RAW),
            (
                ref,
                self.session_id,
                payload.sha256,
                payload.source,
                payload.content_type,
                encoding,
                body,
                size,
            ),
        )
        return ref

    async def emit(
        self,
        kind: EventType,
        payload: BaseModel | dict[str, Any] | None,
        *,
        invocation_id: str | None,
        turn: int,
        step: int,
        author: Author,
        raw: str | None = None,
    ) -> AgentEvent:
        """Record the next event (and the turn's start or end) in one transaction."""
        seq = self.next_seq
        event = AgentEvent(
            session_id=self.session_id,
            seq=seq,
            event_id=event_id(self.session_id, seq),
            invocation_id=invocation_id,
            turn_no=turn,
            step_no=step,
            author=author,
            type=kind,
            ts=self.clock(),
            payload=as_payload(payload),
            raw_ref=raw,
        )
        await self.write(event)
        self.next_seq = seq + 1
        return event

    async def write(self, event: AgentEvent) -> bool:
        """Write one prepared event; False when an identical one was already there."""
        sha = event_sha256(event)
        async with self.conn.transaction():
            cur = await self.conn.execute(
                self._sql(_INSERT_EVENT),
                (
                    event.session_id,
                    event.seq,
                    event.event_id,
                    event.invocation_id,
                    event.turn_no,
                    event.step_no,
                    event.author.value,
                    event.type.value,
                    event.ts,
                    dumps(event.payload),
                    event.raw_ref,
                    sha,
                ),
            )
            if await cur.fetchone() is None:
                cur = await self.conn.execute(self._sql(_EXISTING), (event.session_id, event.seq))
                row = await cur.fetchone()
                if row is None or row[0] != sha:
                    raise ValueError(f"event {event.event_id} already exists with other content")
                return False
            await self._turn(event)
            await self.conn.execute(self._sql(_NEXT_SEQ), (event.seq + 1, event.session_id))
        return True

    async def _turn(self, event: AgentEvent) -> None:
        if event.type is EventType.USER_MESSAGE:
            await self.conn.execute(self._sql(_STARTED), (event.ts, event.invocation_id))
        elif event.type is EventType.INVOCATION_END:
            end = InvocationEndPayload.model_validate(event.payload)
            await self.conn.execute(
                self._sql(_ENDED),
                (
                    end.status.value,
                    end.reason,
                    end.last_finish_reason.value if end.last_finish_reason else None,
                    end.steps,
                    end.tool_calls,
                    end.input_tokens,
                    end.output_tokens,
                    end.reasoning_tokens,
                    end.cost_usd,
                    event.ts,
                    event.invocation_id,
                ),
            )
