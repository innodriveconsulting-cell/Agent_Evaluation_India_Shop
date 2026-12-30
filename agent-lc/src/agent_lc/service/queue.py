# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/queue.py
"""The turn queue (design section 3.11): ``agent_lc_v1.turn_jobs``.

Rules (the claim, heartbeat and recovery logic of ``harness/orchestrator/queue.py``,
adapted from runs to turns):
- Enqueue is idempotent on the caller's ``request_id``: a repeat returns the existing job.
- A turn waits in line behind the unfinished turn of its session (``queued_behind``), so
  turns of a session run one at a time, in the order they were sent (decision O8). A
  partial unique index makes a second claimed turn per session impossible.
- Claims happen one at a time (a transaction-level advisory lock) with ``FOR UPDATE SKIP
  LOCKED``, within per-provider concurrency limits.
- Inside the claim's lock the worker's key check names the API keys at their stop; a turn on
  such a key is claimed with ``blocked`` set, and the worker ends it as ``budget_blocked``
  without calling the model.
- A claimed turn whose heartbeat is older than the stale limit belongs to a lost worker: if
  its invocation already ended, the job is closed with that status (never run twice);
  otherwise the recovering worker takes it over and closes it as ``infra_error``
  (``worker_lost``). The backend never re-runs a turn; the caller decides.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import psycopg

from agent_lc.common.canonical import dumps
from agent_lc.common.schemas.messages import Message
from agent_lc.service.db import sql_for
from agent_lc.service.events import InvocationStatus
from agent_lc.service.ids import new_invocation_id, new_job_id
from agent_lc.service.store import SessionRow, get_session

CLAIM_LOCK: Final = 7_340_033  # advisory lock key for turn claims (the harness uses 7_340_031)
KeyCheck = Callable[[psycopg.AsyncConnection[Any]], Awaitable[Sequence[str]]]


@dataclass(frozen=True)
class JobRow:
    """A turn job as stored."""

    job_id: str
    session_id: str
    invocation_id: str
    caller_id: str
    request_id: str | None
    message: Message
    provider: str
    model: str
    key_label: str | None
    max_calls: int
    queued_behind: str | None
    status: str
    result_status: str | None
    retryable: bool
    claimed_by: str | None
    created_at: datetime
    finished_at: datetime | None
    turn_no: int
    run_options: dict[str, Any]


_JOB_COLUMNS = (
    "j.job_id, j.session_id, j.invocation_id, j.caller_id, j.request_id, j.message, j.provider, "
    "j.model, j.key_label, j.max_calls, j.queued_behind, j.status, j.result_status, "
    "j.retryable, j.claimed_by, j.created_at, j.finished_at, i.turn_no, i.run_options"
)
_JOB_FROM = "{agent}.turn_jobs j JOIN {agent}.invocations i USING (invocation_id)"


def _job(row: Any) -> JobRow:
    return JobRow(
        job_id=row[0],
        session_id=row[1],
        invocation_id=row[2],
        caller_id=row[3],
        request_id=row[4],
        message=Message.model_validate(row[5]),
        provider=row[6],
        model=row[7],
        key_label=row[8],
        max_calls=row[9],
        queued_behind=row[10],
        status=row[11],
        result_status=row[12],
        retryable=row[13],
        claimed_by=row[14],
        created_at=row[15],
        finished_at=row[16],
        turn_no=row[17],
        run_options=dict(row[18]),
    )


async def get_job(
    conn: psycopg.AsyncConnection[Any], *, schema: str, job_id: str
) -> JobRow | None:
    """A job, or None."""
    sql = f"SELECT {_JOB_COLUMNS} FROM {_JOB_FROM} WHERE j.job_id = %s"
    cur = await conn.execute(sql_for(sql, schema), (job_id,))
    row = await cur.fetchone()
    return _job(row) if row else None


async def job_for_request(
    conn: psycopg.AsyncConnection[Any], *, schema: str, caller_id: str, request_id: str
) -> JobRow | None:
    """The job a caller already made for a request id, or None."""
    sql = f"SELECT {_JOB_COLUMNS} FROM {_JOB_FROM} WHERE j.caller_id = %s AND j.request_id = %s"
    cur = await conn.execute(sql_for(sql, schema), (caller_id, request_id))
    row = await cur.fetchone()
    return _job(row) if row else None


_BEHIND = """
SELECT job_id FROM {agent}.turn_jobs WHERE session_id = %s AND status IN ('queued', 'claimed')
ORDER BY created_at DESC, job_id DESC LIMIT 1"""
_INSERT_INVOCATION = """
INSERT INTO {agent}.invocations (invocation_id, session_id, turn_no, run_options)
VALUES (%s, %s, %s, %s::jsonb)"""
_INSERT_JOB = """
INSERT INTO {agent}.turn_jobs (job_id, session_id, invocation_id, caller_id, request_id,
    message, provider, model, key_label, max_calls, queued_behind)
VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s)"""
_TURNS = "UPDATE {agent}.sessions SET turns = %s, updated_at = now() WHERE session_id = %s"


async def enqueue_turn(
    conn: psycopg.AsyncConnection[Any],
    *,
    schema: str,
    session: SessionRow,
    caller_id: str,
    message: Message,
    request_id: str | None,
    run_options: Mapping[str, Any],
    provider: str,
    model: str,
    key_label: str | None,
    max_calls: int,
) -> JobRow:
    """Queue one turn for a session; return the job (the existing one for a repeated request)."""
    async with conn.transaction():
        locked = await get_session(conn, schema=schema, session_id=session.session_id, lock=True)
        assert locked is not None
        if request_id is not None:
            existing = await job_for_request(
                conn, schema=schema, caller_id=caller_id, request_id=request_id
            )
            if existing is not None:
                return existing
        cur = await conn.execute(sql_for(_BEHIND, schema), (session.session_id,))
        behind = await cur.fetchone()
        turn_no = locked.turns + 1
        invocation_id, job_id = new_invocation_id(), new_job_id()
        await conn.execute(
            sql_for(_INSERT_INVOCATION, schema),
            (invocation_id, session.session_id, turn_no, dumps(dict(run_options))),
        )
        await conn.execute(
            sql_for(_INSERT_JOB, schema),
            (
                job_id,
                session.session_id,
                invocation_id,
                caller_id,
                request_id,
                dumps(message.model_dump(mode="json")),
                provider,
                model,
                key_label,
                max_calls,
                behind[0] if behind else None,
            ),
        )
        await conn.execute(sql_for(_TURNS, schema), (turn_no, session.session_id))
    job = await get_job(conn, schema=schema, job_id=job_id)
    assert job is not None
    return job


_PICK = """
SELECT j.job_id FROM {agent}.turn_jobs j
WHERE j.status = 'queued'
  AND (j.queued_behind IS NULL OR EXISTS (SELECT 1 FROM {agent}.turn_jobs b
       WHERE b.job_id = j.queued_behind AND b.status IN ('done', 'failed')))
  AND NOT EXISTS (SELECT 1 FROM {agent}.turn_jobs c
       WHERE c.session_id = j.session_id AND c.status = 'claimed')
  AND (SELECT count(*) FROM {agent}.turn_jobs c WHERE c.status = 'claimed'
       AND c.provider = j.provider)
      < coalesce((%(limits)s::jsonb ->> j.provider)::int, %(default_limit)s)
ORDER BY j.created_at, j.job_id
LIMIT 1 FOR UPDATE OF j SKIP LOCKED"""
_CLAIM = """
UPDATE {agent}.turn_jobs SET status = 'claimed', claimed_by = %s, claimed_at = now(),
    heartbeat_at = now() WHERE job_id = %s"""


@dataclass(frozen=True)
class Claimed:
    """A claimed turn and its session; ``blocked`` when its API key is at its stop."""

    job: JobRow
    session: SessionRow
    blocked: bool = False


async def claim_turn(
    conn: psycopg.AsyncConnection[Any],
    *,
    schema: str,
    worker_id: str,
    limits: Mapping[str, int],
    default_limit: int,
    key_check: KeyCheck | None = None,
) -> Claimed | None:
    """Claim the next turn that may start, or return None."""
    params = {"limits": dumps(dict(limits)), "default_limit": default_limit}
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", (CLAIM_LOCK,))
        blocked_keys = set(await key_check(conn)) if key_check is not None else set()
        cur = await conn.execute(sql_for(_PICK, schema), params)
        row = await cur.fetchone()
        if row is None:
            return None
        await conn.execute(sql_for(_CLAIM, schema), (worker_id, row[0]))
        job = await get_job(conn, schema=schema, job_id=row[0])
        assert job is not None
        session = await get_session(conn, schema=schema, session_id=job.session_id)
        assert session is not None
    return Claimed(job, session, blocked=job.key_label in blocked_keys)


async def heartbeat(
    conn: psycopg.AsyncConnection[Any], *, schema: str, claimers: Sequence[str]
) -> int:
    """Mark every turn claimed by these claimers (one worker's slots) as alive; return the count.

    One statement per worker and interval, over the worker's one heartbeat connection.
    """
    cur = await conn.execute(
        sql_for(
            "UPDATE {agent}.turn_jobs SET heartbeat_at = now() WHERE status = 'claimed' "
            "AND claimed_by = ANY(%s)",
            schema,
        ),
        (list(claimers),),
    )
    return cur.rowcount


_FINISH = """
UPDATE {agent}.turn_jobs SET status = %s, result_status = %s, retryable = %s, claimed_by = NULL,
    finished_at = now() WHERE job_id = %s AND status = 'claimed'"""


async def finish_turn(
    conn: psycopg.AsyncConnection[Any], *, schema: str, job_id: str, status: InvocationStatus
) -> None:
    """Close a claimed turn: ``failed`` for failed turns, else ``done``."""
    state = "failed" if status.failed else "done"
    await conn.execute(sql_for(_FINISH, schema), (state, status.value, status.retryable, job_id))


_CLOSE_ENDED = """
UPDATE {agent}.turn_jobs j SET status = CASE WHEN i.status IN ('infra_error', 'error')
        THEN 'failed' ELSE 'done' END,
    result_status = i.status, retryable = (i.status = 'infra_error'), claimed_by = NULL,
    finished_at = now()
FROM {agent}.invocations i
WHERE i.invocation_id = j.invocation_id AND j.status = 'claimed' AND i.status IS NOT NULL
  AND j.heartbeat_at < now() - make_interval(secs => %s)"""
_TAKE_LOST = """
UPDATE {agent}.turn_jobs SET claimed_by = %s, heartbeat_at = now()
WHERE status = 'claimed' AND heartbeat_at < now() - make_interval(secs => %s)
RETURNING job_id"""


async def take_lost(
    conn: psycopg.AsyncConnection[Any], *, schema: str, worker_id: str, stale_s: float
) -> list[Claimed]:
    """Close lost turns that already ended; take over the others (to close as worker_lost)."""
    taken: list[Claimed] = []
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", (CLAIM_LOCK,))
        await conn.execute(sql_for(_CLOSE_ENDED, schema), (stale_s,))
        cur = await conn.execute(sql_for(_TAKE_LOST, schema), (worker_id, stale_s))
        for (job_id,) in await cur.fetchall():
            job = await get_job(conn, schema=schema, job_id=job_id)
            assert job is not None
            session = await get_session(conn, schema=schema, session_id=job.session_id)
            assert session is not None
            taken.append(Claimed(job, session))
    return taken


@dataclass(frozen=True)
class ProviderQueue:
    """Queue state of one provider."""

    queued: int
    running: int
    oldest_queued_s: float | None


@dataclass(frozen=True)
class QueueStats:
    """What ``GET /health`` reports about the queue (design 3.12, O8)."""

    queued: int
    running: int
    per_provider: dict[str, ProviderQueue]
    sessions_waiting: int  # sessions with a turn waiting behind another of the same session
    oldest_wait_behind_s: float | None


_STATS = """
SELECT provider, count(*) FILTER (WHERE status = 'queued'),
    count(*) FILTER (WHERE status = 'claimed'),
    extract(epoch FROM now() - min(created_at) FILTER (WHERE status = 'queued'))
FROM {agent}.turn_jobs WHERE status IN ('queued', 'claimed') GROUP BY provider"""
_WAITING = """
SELECT count(DISTINCT j.session_id), extract(epoch FROM now() - min(j.created_at))
FROM {agent}.turn_jobs j JOIN {agent}.turn_jobs b ON b.job_id = j.queued_behind
WHERE j.status = 'queued' AND b.status IN ('queued', 'claimed')"""


async def queue_stats(conn: psycopg.AsyncConnection[Any], *, schema: str) -> QueueStats:
    """Turns queued and running, per provider, and turns waiting in line behind another."""
    cur = await conn.execute(sql_for(_STATS, schema))
    per: dict[str, ProviderQueue] = {}
    for provider, queued, running, oldest in await cur.fetchall():
        per[str(provider)] = ProviderQueue(
            int(queued), int(running), float(oldest) if oldest is not None else None
        )
    cur = await conn.execute(sql_for(_WAITING, schema))
    row = await cur.fetchone()
    waiting = int(row[0]) if row else 0
    oldest_behind = float(row[1]) if row and row[1] is not None else None
    return QueueStats(
        queued=sum(p.queued for p in per.values()),
        running=sum(p.running for p in per.values()),
        per_provider=per,
        sessions_waiting=waiting,
        oldest_wait_behind_s=oldest_behind,
    )


_WAITING_LONG = """
SELECT j.job_id, j.session_id, extract(epoch FROM now() - j.created_at)
FROM {agent}.turn_jobs j JOIN {agent}.turn_jobs b ON b.job_id = j.queued_behind
WHERE j.status = 'queued' AND b.status IN ('queued', 'claimed')
  AND j.created_at < now() - make_interval(secs => %s)
ORDER BY j.created_at"""


async def waiting_behind(
    conn: psycopg.AsyncConnection[Any], *, schema: str, older_than_s: float
) -> list[tuple[str, str, float]]:
    """(job, session, seconds) of turns waiting behind their session's turn for a long time."""
    cur = await conn.execute(sql_for(_WAITING_LONG, schema), (older_than_s,))
    return [(str(a), str(b), float(c)) for a, b, c in await cur.fetchall()]
