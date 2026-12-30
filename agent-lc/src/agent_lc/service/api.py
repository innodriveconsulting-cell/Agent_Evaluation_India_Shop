# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/api.py
"""The agent API (agent-contract@1, design section 4): FastAPI, OpenAPI at ``/openapi.json``.

The API is the front door: it authenticates the caller, creates or finds the session,
queues the turn and answers reads. It never calls a model; workers do (``worker.py``). In
single-process mode (``agent serve --workers N``) the same process also runs a worker with
N slots, with the same queue and tables, so behaviour is identical.

Errors are JSON ``{"error": <code>, "detail": <fixed text>}``; never stack traces, hosts or
SQL. A sync ``/run`` waits for its turn up to ``AGENT_SYNC_TIMEOUT_S`` (polling every
250 ms), then answers ``202`` with the job, so the caller can poll ``/jobs/{id}``.
"""

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from agent_lc.common.schemas.messages import user_text
from agent_lc.service import CONTRACT_VERSION, __version__
from agent_lc.service.db import connect
from agent_lc.service.events import AgentEvent, EventType, FinishReason, InvocationEndPayload
from agent_lc.service.ids import SESSION_ID_RE, USER_ID_RE, new_session_id
from agent_lc.service.keycap import known_key
from agent_lc.service.profiles import LoadedProfile
from agent_lc.service.queue import JobRow, enqueue_turn, get_job, queue_stats
from agent_lc.service.runtime import Runtime
from agent_lc.service.store import (
    SessionExistsError,
    SessionRow,
    caller_for_key,
    create_session,
    get_session,
    list_invocations,
    list_sessions,
    load_events,
    register_profiles,
)
from agent_lc.service.worker import Worker

POLL_S: Final = 0.25
ENVIRONMENT_TTL_S: Final = 30.0
SessionId = Annotated[str, Field(pattern=SESSION_ID_RE.pattern)]
UserId = Annotated[str, Field(pattern=USER_ID_RE.pattern)]
AppName = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")]
RequestId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,159}$")]


class ApiError(HTTPException):
    """An error with a fixed code and text."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(status_code=status, detail=detail)
        self.code = code


class Strict(BaseModel):
    """Request bodies reject unknown fields."""

    model_config = ConfigDict(extra="forbid")


class RunOptions(Strict):
    """Per-turn options (ADK ``RunConfig``-like), capped by the profile."""

    max_model_calls: int | None = Field(default=None, ge=1)
    seed: int | None = Field(default=None, ge=0)


class CreateSessionBody(Strict):
    """``POST /apps/{app}/users/{user_id}/sessions``."""

    session_id: SessionId | None = None
    state: dict[str, Any] = Field(default_factory=dict)


class RunBody(Strict):
    """``POST /run`` and ``POST /run_sse``."""

    app: AppName
    user_id: UserId
    session_id: SessionId | None = None
    message: str = Field(min_length=1, max_length=20000)
    mode: Literal["sync", "async"] = "sync"
    request_id: RequestId | None = None
    run_options: RunOptions = Field(default_factory=RunOptions)


class InvocationOut(BaseModel):
    """One turn of a session."""

    invocation_id: str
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


class SessionOut(BaseModel):
    """A session."""

    session_id: str
    app: str
    user_id: str
    profile_hash: str
    manifest: dict[str, Any]
    state: dict[str, Any]
    turns: int
    created_at: datetime
    invocations: list[InvocationOut] = Field(default_factory=list)


class JobOut(BaseModel):
    """A queued or finished turn."""

    job_id: str
    session_id: str
    invocation_id: str
    turn_no: int
    state: str  # queued, claimed, done, failed
    status: str | None  # the turn's status once finished
    retryable: bool
    queued_behind: str | None
    created_at: datetime
    finished_at: datetime | None


class TurnOut(BaseModel):
    """How a finished turn ended."""

    status: str
    reason: str | None
    last_finish_reason: FinishReason | None
    reply: str
    steps: int


class RunOut(BaseModel):
    """The answer of ``POST /run``: the job, and for a finished sync turn its result and events."""

    session_id: str
    invocation_id: str
    job: JobOut
    result: TurnOut | None = None
    events: list[AgentEvent] = Field(default_factory=list)


class EventsOut(BaseModel):
    """A page of events."""

    events: list[AgentEvent]
    next_after_seq: int


class SessionsOut(BaseModel):
    """A page of sessions."""

    sessions: list[SessionOut]
    next_cursor: str | None


class ProfileOut(BaseModel):
    """A loaded profile."""

    app: str
    version: str
    hash: str


class HealthOut(BaseModel):
    """Backend health, versions and queue state (design 3.12, O8)."""

    status: str
    backend: str
    backend_version: str
    contract_version: str
    mcp: dict[str, Any]
    profiles: list[ProfileOut]
    queue: dict[str, Any]


def _job_out(job: JobRow) -> JobOut:
    return JobOut(
        job_id=job.job_id,
        session_id=job.session_id,
        invocation_id=job.invocation_id,
        turn_no=job.turn_no,
        state=job.status,
        status=job.result_status,
        retryable=job.retryable,
        queued_behind=job.queued_behind,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


def _session_out(session: SessionRow, invocations: list[Any] | None = None) -> SessionOut:
    return SessionOut(
        session_id=session.session_id,
        app=session.app,
        user_id=session.user_id,
        profile_hash=session.profile_hash,
        manifest=session.manifest,
        state=session.state,
        turns=session.turns,
        created_at=session.created_at,
        invocations=[InvocationOut(**vars(i)) for i in invocations or []],
    )


class EnvironmentCache:
    """The tool server's part of the manifest, cached for a short time."""

    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self._value: dict[str, Any] | None = None
        self._at = 0.0
        self._lock = asyncio.Lock()

    async def get(self) -> dict[str, Any]:
        """The environment (raises ApiError 503 when the tool server is unreachable)."""
        async with self._lock:
            if self._value is None or time.monotonic() - self._at > ENVIRONMENT_TTL_S:
                try:
                    self._value = await self.runtime.mcp.environment()
                except Exception as exc:  # noqa: BLE001 (any failure: the tools are not there)
                    raise ApiError(
                        503, "tools_unavailable", "the tool server is not reachable"
                    ) from exc
                self._at = time.monotonic()
            return dict(self._value)


def create_app(runtime: Runtime, *, worker_slots: int = 0) -> FastAPI:
    """The API app; with ``worker_slots`` it also runs a worker (single-process mode)."""
    schema = runtime.settings.schema
    environment = EnvironmentCache(runtime)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        conn = await connect(runtime.settings.database_url)
        try:
            await register_profiles(conn, schema=schema, profiles=runtime.profiles)
        finally:
            await conn.close()
        worker = Worker(runtime, slots=worker_slots) if worker_slots else None
        task = asyncio.create_task(worker.run()) if worker else None
        try:
            yield
        finally:
            if worker is not None and task is not None:
                worker.stop()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(
        title=f"Agent backend ({runtime.backend})",
        version=__version__,
        description=f"{CONTRACT_VERSION}: see docs/agent_experiment_split.md, section 4.",
        lifespan=lifespan,
    )

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code, content={"error": exc.code, "detail": exc.detail}
        )

    async def db() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        conn = await connect(runtime.settings.database_url)
        try:
            yield conn
        finally:
            await conn.close()

    Db = Annotated[psycopg.AsyncConnection[Any], Depends(db)]  # noqa: N806 (a type alias)

    async def caller(conn: Db, authorization: Annotated[str | None, Header()] = None) -> str:
        scheme, _, key = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not key:
            raise ApiError(401, "unauthorized", "a caller key is required (Bearer)")
        found = await caller_for_key(conn, schema=schema, key=key.strip())
        if found is None:
            raise ApiError(401, "unauthorized", "unknown or revoked caller key")
        return found

    Caller = Annotated[str, Depends(caller)]  # noqa: N806 (a type alias)

    async def own_session(conn: Any, caller_id: str, session_id: str) -> SessionRow:
        session = await get_session(conn, schema=schema, session_id=session_id)
        if session is None or session.caller_id != caller_id:
            raise ApiError(404, "not_found", "no such session")
        return session

    def profile_for(app_name: str) -> LoadedProfile:
        loaded = runtime.profiles.current(app_name)
        if loaded is None:
            raise ApiError(404, "unknown_app", f"no agent profile named {app_name}")
        return loaded

    async def new_session(
        conn: Any,
        caller_id: str,
        app_name: str,
        user_id: str,
        session_id: str | None,
        state: dict[str, Any] | None = None,
    ) -> SessionRow:
        loaded = profile_for(app_name)
        manifest = runtime.manifest(loaded, await environment.get())
        try:
            return await create_session(
                conn,
                schema=schema,
                session_id=session_id or new_session_id(),
                caller_id=caller_id,
                user_id=user_id,
                profile=loaded,
                manifest=manifest,
                state=state,
            )
        except SessionExistsError as exc:
            raise ApiError(409, "session_exists", "a session with this id exists") from exc

    @app.post("/apps/{app_name}/users/{user_id}/sessions", status_code=201)
    async def create_session_endpoint(
        app_name: AppName, user_id: UserId, body: CreateSessionBody, conn: Db, caller_id: Caller
    ) -> SessionOut:
        """Create a session (optionally under a chosen id)."""
        return _session_out(
            await new_session(conn, caller_id, app_name, user_id, body.session_id, body.state)
        )

    async def enqueue(conn: Any, caller_id: str, body: RunBody) -> JobRow:
        session = None
        if body.session_id is not None:
            session = await get_session(conn, schema=schema, session_id=body.session_id)
        if session is None:
            session = await new_session(conn, caller_id, body.app, body.user_id, body.session_id)
        elif (session.caller_id, session.app, session.user_id) != (
            caller_id,
            body.app,
            body.user_id,
        ):
            raise ApiError(404, "not_found", "no such session for this caller, app and user")
        loaded = runtime.profiles.by_hash.get(session.profile_hash)
        if loaded is None:
            raise ApiError(409, "profile_not_loaded", "the session's profile is not loaded")
        key = runtime.key_label(loaded)
        if not await known_key(conn, schema=schema, key_label=key):
            raise ApiError(409, "no_key_cap", f"no spend cap is set for {key} (api_keys)")
        if not runtime.prices.is_priced(loaded.profile.model, datetime.now(UTC).date()):
            raise ApiError(409, "no_price", f"no verified price for {loaded.profile.model}")
        options = body.run_options.model_dump(exclude_none=True)
        return await enqueue_turn(
            conn,
            schema=schema,
            session=session,
            caller_id=caller_id,
            message=user_text(body.message),
            request_id=body.request_id,
            run_options=options,
            provider=loaded.profile.provider,
            model=loaded.profile.model,
            key_label=key,
            max_calls=runtime.max_calls(loaded, options),
        )

    async def turn_result(conn: Any, job: JobRow) -> tuple[TurnOut | None, list[AgentEvent]]:
        events = await load_events(
            conn, schema=schema, session_id=job.session_id, invocation_id=job.invocation_id
        )
        end = next((e for e in events if e.type is EventType.INVOCATION_END), None)
        if end is None:
            return None, events
        closing = InvocationEndPayload.model_validate(end.payload)
        reply = next(
            (
                str(e.payload.get("text", ""))
                for e in reversed(events)
                if e.type is EventType.AGENT_MESSAGE
            ),
            "",
        )
        out = TurnOut(
            status=closing.status.value,
            reason=closing.reason,
            last_finish_reason=closing.last_finish_reason,
            reply=reply,
            steps=closing.steps,
        )
        return out, events

    @app.post("/run", responses={202: {"model": RunOut}})
    async def run(body: RunBody, conn: Db, caller_id: Caller) -> Any:
        """Create or resume a session and run one turn (sync waits for it, async does not)."""
        job = await enqueue(conn, caller_id, body)
        if body.mode == "sync":
            deadline = time.monotonic() + runtime.settings.sync_timeout_s
            while job.status not in ("done", "failed") and time.monotonic() < deadline:
                await asyncio.sleep(POLL_S)
                current = await get_job(conn, schema=schema, job_id=job.job_id)
                assert current is not None
                job = current
        out = RunOut(session_id=job.session_id, invocation_id=job.invocation_id, job=_job_out(job))
        if job.status in ("done", "failed"):
            out.result, out.events = await turn_result(conn, job)
            return out
        return JSONResponse(status_code=202, content=out.model_dump(mode="json"))

    @app.post("/run_sse")
    async def run_sse(body: RunBody, conn: Db, caller_id: Caller) -> StreamingResponse:
        """As ``/run``, streaming the turn's events as they are written."""
        job = await enqueue(conn, caller_id, body)

        async def stream() -> AsyncIterator[str]:
            reader = await connect(runtime.settings.database_url)
            try:
                after = -1
                deadline = time.monotonic() + runtime.settings.sync_timeout_s
                while time.monotonic() < deadline:
                    events = await load_events(
                        reader,
                        schema=schema,
                        session_id=job.session_id,
                        after_seq=after,
                        invocation_id=job.invocation_id,
                    )
                    for event in events:
                        after = event.seq
                        yield f"event: {event.type.value}\ndata: {event.model_dump_json()}\n\n"
                        if event.type is EventType.INVOCATION_END:
                            return
                    await asyncio.sleep(POLL_S)
                yield f'event: timeout\ndata: {{"job_id": "{job.job_id}"}}\n\n'
            finally:
                await reader.close()

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/jobs/{job_id}")
    async def job_endpoint(job_id: str, conn: Db, caller_id: Caller) -> JobOut:
        """A job's state."""
        job = await get_job(conn, schema=schema, job_id=job_id)
        if job is None or job.caller_id != caller_id:
            raise ApiError(404, "not_found", "no such job")
        return _job_out(job)

    @app.get("/sessions/{session_id}")
    async def session_endpoint(session_id: str, conn: Db, caller_id: Caller) -> SessionOut:
        """A session with its turns."""
        session = await own_session(conn, caller_id, session_id)
        invocations = await list_invocations(conn, schema=schema, session_id=session_id)
        return _session_out(session, invocations)

    @app.get("/sessions/{session_id}/events")
    async def events_endpoint(
        session_id: str,
        conn: Db,
        caller_id: Caller,
        after_seq: Annotated[int, Query(ge=-1)] = -1,
        invocation_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=5000)] = 500,
    ) -> EventsOut:
        """A session's events in order."""
        await own_session(conn, caller_id, session_id)
        events = await load_events(
            conn,
            schema=schema,
            session_id=session_id,
            after_seq=after_seq,
            invocation_id=invocation_id,
            limit=limit,
        )
        return EventsOut(events=events, next_after_seq=events[-1].seq if events else after_seq)

    @app.get("/apps/{app_name}/users/{user_id}/sessions")
    async def sessions_endpoint(
        app_name: AppName,
        user_id: UserId,
        conn: Db,
        caller_id: Caller,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        cursor: str | None = None,
    ) -> SessionsOut:
        """The caller's sessions of one user."""
        rows = await list_sessions(
            conn,
            schema=schema,
            caller_id=caller_id,
            app=app_name,
            user_id=user_id,
            limit=limit,
            after=cursor,
        )
        nxt = rows[-1].session_id if len(rows) == limit else None
        return SessionsOut(sessions=[_session_out(r) for r in rows], next_cursor=nxt)

    @app.get("/health")
    async def health(conn: Db) -> HealthOut:
        """Status, versions, the tool server and the queue (no key needed)."""
        try:
            mcp: dict[str, Any] = await environment.get()
            status = "ok"
        except ApiError:
            mcp, status = {"error": "the tool server is not reachable"}, "degraded"
        stats = await queue_stats(conn, schema=schema)
        return HealthOut(
            status=status,
            backend=runtime.backend,
            backend_version=runtime.backend_version,
            contract_version=CONTRACT_VERSION,
            mcp=mcp,
            profiles=[
                ProfileOut(app=p.profile.app, version=p.profile.version, hash=p.profile_hash)
                for p in runtime.profiles.all()
            ],
            queue={
                "queued": stats.queued,
                "running": stats.running,
                "per_provider": {k: vars(v) for k, v in stats.per_provider.items()},
                "sessions_waiting": stats.sessions_waiting,
                "oldest_wait_behind_s": stats.oldest_wait_behind_s,
            },
        )

    return app
