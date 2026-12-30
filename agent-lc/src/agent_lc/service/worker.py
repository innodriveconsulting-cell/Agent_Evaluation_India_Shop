# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/worker.py
"""The worker: claims queued turns and runs them, ``AGENT_WORKER_SLOTS`` at a time.

Workers are stateless (all state in Postgres, settings from the environment), so any number
can run (``docker compose up --scale agent-lc-worker=N``) and a move to Kubernetes is a
deployment change only. Each slot holds its own database connection and runs one turn at a
time: claim (per-session order, provider limits, key caps inside the claim's lock), run the
engine, close the job. One heartbeat task per worker, on its own connection, stamps every
claimed turn of the worker's slots every ``AGENT_HEARTBEAT_S``. Slot 0 also closes the turns of
lost workers. SIGTERM and SIGINT let every slot finish its current turn, then stop. A lost
database connection is replaced (backoff up to 30 s) and a turn it interrupted is closed as
``infra_error``; the worker does not exit for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from typing import Any, Final

import psycopg

from agent_lc.common.db import DatabaseConfigError
from agent_lc.common.retry import infrastructure_class
from agent_lc.service.db import connect
from agent_lc.service.events import (
    Author,
    ErrorKind,
    ErrorPayload,
    EventType,
    InvocationEndPayload,
    InvocationStatus,
    UserMessagePayload,
)
from agent_lc.service.keycap import key_spends
from agent_lc.service.queue import (
    Claimed,
    claim_turn,
    finish_turn,
    heartbeat,
    take_lost,
    waiting_behind,
)
from agent_lc.service.recorder import Recorder
from agent_lc.service.runtime import Runtime
from agent_lc.service.store import get_session, load_events
from agent_lc.service.turn import TurnResult

LOGGER = logging.getLogger("agent_lc.worker")
# A connection the server or the network closed (Neon drops idle connections: "SSL error:
# unexpected eof"); the slot or heartbeat reconnects instead of the worker exiting.
CONNECTION_LOST: Final = (psycopg.OperationalError, psycopg.InterfaceError)
RECONNECT_FIRST_S: Final = 1.0
RECONNECT_MAX_S: Final = 30.0


async def close_without_run(
    conn: psycopg.AsyncConnection[Any],
    *,
    schema: str,
    claimed: Claimed,
    status: InvocationStatus,
    reason: str,
    kind: ErrorKind,
    error_class: str,
    infrastructure: bool,
) -> None:
    """End a claimed turn the engine did not (or could not) run, with its events."""
    job = claimed.job
    session = await get_session(conn, schema=schema, session_id=job.session_id)
    assert session is not None
    rec = Recorder(conn, schema=schema, session_id=job.session_id, next_seq=session.next_seq)
    events = await load_events(
        conn, schema=schema, session_id=job.session_id, invocation_id=job.invocation_id
    )
    has_message = any(e.type is EventType.USER_MESSAGE for e in events)
    ended = next((e for e in events if e.type is EventType.INVOCATION_END), None)
    if ended is not None:  # the turn ended after all: close the job with its own status
        recorded = InvocationEndPayload.model_validate(ended.payload).status
        await finish_turn(conn, schema=schema, job_id=job.job_id, status=recorded)
        return

    async def emit(kind_: EventType, payload: Any, author: Author) -> None:
        await rec.emit(
            kind_,
            payload,
            invocation_id=job.invocation_id,
            turn=job.turn_no,
            step=0,
            author=author,
        )

    if not has_message:
        user = UserMessagePayload(message=job.message, run_options=job.run_options)
        await emit(EventType.USER_MESSAGE, user, Author.USER)
    error = ErrorPayload(
        kind=kind,
        infrastructure=infrastructure,
        error_class=error_class,
        message=reason,
        turn_no=job.turn_no,
        step_no=0,
    )
    await emit(EventType.ERROR, error, Author.SYSTEM)
    end = InvocationEndPayload(status=status, reason=reason, steps=0, cost_usd=0.0)
    await emit(EventType.INVOCATION_END, end, Author.SYSTEM)
    await finish_turn(conn, schema=schema, job_id=job.job_id, status=status)


class Worker:
    """Runs turns from the queue until stopped (or idle, when asked)."""

    def __init__(
        self, runtime: Runtime, worker_id: str | None = None, slots: int | None = None
    ) -> None:
        self.rt = runtime
        self.settings = runtime.settings
        self.worker_id = worker_id or self.settings.worker_id
        self.slots = slots or self.settings.slots
        self.stopping = asyncio.Event()
        self.turns = 0
        self._reported_waits: set[str] = set()

    def stop(self) -> None:
        """Let every slot finish its current turn, then stop."""
        self.stopping.set()

    async def key_check(self, conn: psycopg.AsyncConnection[Any]) -> list[str]:
        """The API keys at their stop (run inside the claim's lock)."""
        reserve = self.settings.key_call_reserve_usd
        spends = await key_spends(conn, schema=self.settings.schema)
        return [s.key_label for s in spends if s.blocked(reserve)]

    def claimers(self) -> list[str]:
        """The claimer names of this worker's slots (``<worker id>/<slot>``)."""
        return [f"{self.worker_id}/{i}" for i in range(self.slots)]

    async def run(self, *, exit_when_idle: bool = False) -> int:
        """Run all slots and the worker's heartbeat; return the number of turns run."""
        beat = asyncio.create_task(self._heartbeats())
        slots = [asyncio.create_task(self._slot(i, exit_when_idle)) for i in range(self.slots)]
        try:
            await asyncio.gather(*slots)
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat
        return self.turns

    async def _slot(self, index: int, exit_when_idle: bool) -> None:
        claimer = f"{self.worker_id}/{index}"
        conn = await connect(self.settings.database_url)
        try:
            while not self.stopping.is_set():
                claimed: Claimed | None = None
                try:
                    if index == 0:
                        await self.recover(conn)
                    claimed = await claim_turn(
                        conn,
                        schema=self.settings.schema,
                        worker_id=claimer,
                        limits=self.settings.limits,
                        default_limit=self.settings.default_limit,
                        key_check=self.key_check,
                    )
                    if claimed is None:
                        if exit_when_idle:
                            return
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(self.stopping.wait(), self.settings.poll_s)
                        continue
                    await self.process(conn, claimed, claimer)
                except CONNECTION_LOST as exc:
                    LOGGER.warning("db_connection_lost slot=%s error=%s", claimer, exc)
                    conn = await self.reconnect(conn)
                    if claimed is not None:
                        conn = await self.close_interrupted(conn, claimed)
        finally:
            await conn.close()

    async def reconnect(self, conn: psycopg.AsyncConnection[Any]) -> psycopg.AsyncConnection[Any]:
        """A new connection after the old one was lost (Neon drops idle ones).

        Retried with backoff until the database answers: the worker never exits for a lost
        connection (only when it is stopping).
        """
        with contextlib.suppress(Exception):
            await conn.close()
        delay = RECONNECT_FIRST_S
        while True:
            try:
                fresh = await connect(self.settings.database_url)
            except (*CONNECTION_LOST, DatabaseConfigError) as exc:
                if self.stopping.is_set():
                    raise  # stopping: no need to wait for the database
                LOGGER.warning("db_reconnect_failed retry_in_s=%.0f error=%s", delay, exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, RECONNECT_MAX_S)
                continue
            LOGGER.info("db_reconnected")
            return fresh

    async def close_interrupted(
        self, conn: psycopg.AsyncConnection[Any], claimed: Claimed
    ) -> psycopg.AsyncConnection[Any]:
        """End the turn a lost connection interrupted, so it is not left claimed.

        The worker's heartbeat would keep such a turn from the stale recovery. A turn that
        ended after all keeps its own status (``close_without_run``).
        """
        while True:
            try:
                await close_without_run(
                    conn,
                    schema=self.settings.schema,
                    claimed=claimed,
                    status=InvocationStatus.INFRA_ERROR,
                    reason="the database connection was lost during the turn",
                    kind="worker",
                    error_class="db_connection_lost",
                    infrastructure=True,
                )
                return conn
            except CONNECTION_LOST as exc:
                LOGGER.warning("db_connection_lost while closing job=%s error=%s",
                               claimed.job.job_id, exc)  # fmt: skip
                conn = await self.reconnect(conn)

    async def recover(self, conn: psycopg.AsyncConnection[Any]) -> None:
        """Close the turns of lost workers; log turns waiting long in their session's line."""
        schema = self.settings.schema
        for job_id, session_id, wait in await waiting_behind(
            conn, schema=schema, older_than_s=self.settings.scale_wait_s
        ):
            if job_id not in self._reported_waits:
                self._reported_waits.add(job_id)
                LOGGER.warning(
                    "turn_waiting_behind job=%s session=%s wait_s=%.0f", job_id, session_id, wait
                )
        for claimed in await take_lost(
            conn,
            schema=schema,
            worker_id=f"{self.worker_id}/recovery",
            stale_s=self.settings.stale_s,
        ):
            LOGGER.warning(
                "turn_lost job=%s session=%s", claimed.job.job_id, claimed.job.session_id
            )
            await close_without_run(
                conn,
                schema=schema,
                claimed=claimed,
                status=InvocationStatus.INFRA_ERROR,
                reason="the worker running this turn was lost",
                kind="worker",
                error_class="worker_lost",
                infrastructure=True,
            )

    async def _heartbeats(self) -> None:
        """One heartbeat for the whole worker: every claimed turn of its slots, one connection.

        A turn's own connection is busy with the turn and a model call can outlast the stale
        limit, so the stamp comes from this separate task, shared by all slots.
        """
        conn = await connect(self.settings.database_url)
        try:
            while True:
                await asyncio.sleep(self.settings.heartbeat_s)
                try:
                    await heartbeat(conn, schema=self.settings.schema, claimers=self.claimers())
                except CONNECTION_LOST as exc:
                    LOGGER.warning("db_connection_lost heartbeat error=%s", exc)
                    conn = await self.reconnect(conn)
        finally:
            await conn.close()

    async def process(
        self, conn: psycopg.AsyncConnection[Any], claimed: Claimed, claimer: str
    ) -> InvocationStatus:
        """Run one claimed turn and close its job; return the turn's status."""
        schema = self.settings.schema
        job = claimed.job
        if claimed.blocked:
            await close_without_run(
                conn,
                schema=schema,
                claimed=claimed,
                status=InvocationStatus.BUDGET_BLOCKED,
                reason=f"{job.key_label} is at its spend stop",
                kind="budget",
                error_class="key_cap_reached",
                infrastructure=False,
            )
            return InvocationStatus.BUDGET_BLOCKED
        status = await self._run_engine(conn, claimed)
        self.turns += 1
        LOGGER.info(
            "turn_done job=%s session=%s status=%s", job.job_id, job.session_id, status.value
        )
        return status

    async def _run_engine(
        self, conn: psycopg.AsyncConnection[Any], claimed: Claimed
    ) -> InvocationStatus:
        schema = self.settings.schema
        job, session = claimed.job, claimed.session
        loaded = self.rt.profiles.by_hash.get(session.profile_hash)
        if loaded is None:
            status = InvocationStatus.ERROR
            await close_without_run(
                conn,
                schema=schema,
                claimed=claimed,
                status=status,
                reason=f"profile {session.profile_hash} is not loaded by this worker",
                kind="worker",
                error_class="unknown_profile",
                infrastructure=False,
            )
            return status
        # No reload of the session's earlier events: LangGraph's checkpointer holds the
        # conversation, and the only limit is per turn.
        current = await get_session(conn, schema=schema, session_id=session.session_id)
        assert current is not None
        try:
            async with self.rt.mcp.session(session.session_id) as tools:
                rec = Recorder(
                    conn, schema=schema, session_id=session.session_id, next_seq=current.next_seq
                )
                engine_class = self.rt.engine_class
                if engine_class is None:
                    raise RuntimeError("the runtime has no engine class (agent_lc.__main__)")
                engine = engine_class(
                    parser=self.rt.parser(loaded),
                    tools=tools,
                    recorder=rec,
                    loaded=loaded,
                    facts=self.rt.facts.get(loaded.profile.model),
                    prices=self.rt.prices,
                    price_table_sha256=self.rt.price_sha,
                    scaffold=self.rt.scaffold(loaded),
                    key_label=self.rt.key_label(loaded),
                )
                result: TurnResult = await engine.run(job)
        except Exception as exc:  # noqa: BLE001 (MCP unreachable, adapter set-up): end the turn
            infra = infrastructure_class(exc) is not None or isinstance(exc, OSError)
            status = InvocationStatus.INFRA_ERROR if infra else InvocationStatus.ERROR
            await close_without_run(
                conn,
                schema=schema,
                claimed=claimed,
                status=status,
                reason=f"could not run the turn: {type(exc).__name__}",
                kind="environment",
                error_class=infrastructure_class(exc) or type(exc).__name__.lower(),
                infrastructure=infra,
            )
            return status
        await finish_turn(conn, schema=schema, job_id=job.job_id, status=result.status)
        return result.status


def install_signal_handlers(worker: Worker) -> None:
    """SIGTERM and SIGINT stop the worker after the current turns."""
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, worker.stop)
