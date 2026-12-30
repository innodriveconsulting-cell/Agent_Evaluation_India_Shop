"""Run an enqueued experiment: each run is one simulated user in its own session.

``concurrency`` tasks each claim a run, open an attempt (session ``<run_id>-a<n>``), and send
the request's turns one after another with ``POST /run`` (async, ``request_id`` =
``<session_id>:<turn_no>``), waiting for each reply before the next. Many conversations run at
once; the backend's own queue and per-provider limits decide how many turns execute at the
same moment.

What ends what:
- a turn ``infra_error``, or the backend not answering: the attempt ends ``infra_error`` and the
  run gets a new attempt in a new session (up to ``max_attempts_per_run``); more than
  ``max_infra_failures`` such attempts stop the experiment;
- a turn ``error``: the attempt and run fail (final);
- a turn ``budget_blocked`` or a refusal ``no_key_cap``, ``no_price``, ``profile_not_loaded``:
  that agent is stopped (its queued runs do not start);
- ``401 unauthorized``, or the experiment's spend (finished turns plus a reserve for each turn
  in flight) reaching ``budget_usd``: the experiment is stopped;
- other statuses (``completed``, ``output_limit``, ``step_limit``) are the agent's behaviour:
  recorded, and the next scripted turn is sent; ``context_overflow`` ends the conversation.

Resume: a run whose heartbeat went stale is claimed again; its open attempt continues where
it stopped (finished turns are skipped, an unfinished one is re-sent with the same
``request_id``, which returns the job the backend already has).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, Final

from exp_server import registry as reg
from exp_server.client import AgentClient, BackendUnavailableError, ContractError
from exp_server.validate import BackendCheck

log = logging.getLogger("exp_server.runner")

AGENT_STOPPING_CODES: Final = frozenset({"no_key_cap", "no_price", "profile_not_loaded"})
AGENT_STOPPING_404: Final = frozenset({"unknown_app"})
CONTINUE_STATUSES: Final = frozenset({"completed", "output_limit", "step_limit"})
FINISHED_JOB_STATES: Final = frozenset({"done", "failed"})
VERSION_FIELDS: Final = (
    "contract_version",
    "backend_version",
    "catalog_version",
    "index_hash",
    "mcp_tools_sha256",
)


@dataclass(frozen=True)
class RunnerSettings:
    """Timing and the budget reserve."""

    poll_s: float = 2.0
    turn_timeout_s: float = 1800.0
    stale_s: float = 300.0
    reserve_per_call_usd: float = 0.02  # as the backend reserves per possible model call
    default_calls_per_turn: int = 10


class StopExperimentError(Exception):
    """Stop the whole experiment (budget, auth, too many infrastructure failures)."""


class Outcome(Enum):
    """How one attempt ended."""

    DONE = "done"
    RETRY = "infra_error"
    FAILED = "failed"
    STOPPED = "stopped"


def check_from_health(name: str, url: str, health: dict[str, Any]) -> BackendCheck:
    """A ``BackendCheck`` from a fresh ``/health`` (for end snapshots and re-checks)."""
    mcp = health.get("mcp") if isinstance(health.get("mcp"), dict) else {}
    assert isinstance(mcp, dict)
    return BackendCheck(
        name=name,
        url=url,
        caller_key_env="",
        records_schema=None,
        contract_version=str(health.get("contract_version", "")),
        backend_version=str(health.get("backend_version", "")),
        catalog_version=mcp.get("catalog_version"),
        index_hash=mcp.get("index_hash"),
        mcp_tools_sha256=mcp.get("mcp_tools_sha256"),
        health=health,
    )


async def environment_changes(
    conn: reg.Conn, config_id: str, fetch: Callable[[str], dict[str, Any]], phase: str = "start"
) -> tuple[list[str], dict[str, BackendCheck]]:
    """Differences between each backend now and its snapshot; also the fresh checks."""
    snaps = {
        str(s["backend"]): s
        for s in await reg.fetch_all(
            conn,
            f"SELECT * FROM {reg.S}.environment_snapshots WHERE config_id = %s AND phase = %s",
            (config_id, phase),
        )
    }
    agents = await reg.fetch_all(
        conn, f"SELECT * FROM {reg.S}.experiment_agents WHERE config_id = %s", (config_id,)
    )
    urls = {str(a["backend"]): str(a["backend_url"]) for a in agents}
    changes: list[str] = []
    checks: dict[str, BackendCheck] = {}
    for name, url in sorted(urls.items()):
        try:
            health = await asyncio.to_thread(fetch, url)
        except BackendUnavailableError as exc:
            changes.append(f"backend {name}: not reachable ({exc})")
            continue
        check = check_from_health(name, url, health)
        checks[name] = check
        snap = snaps.get(name)
        for field in VERSION_FIELDS:
            before = snap.get(field) if snap else None
            now = getattr(check, field)
            if before != now:
                changes.append(f"backend {name}: {field} {before} -> {now}")
        loaded = {
            f"{p.get('app')}@{p.get('version')}": p.get("hash") for p in health.get("profiles", [])
        }
        for a in (a for a in agents if a["backend"] == name):
            ref = f"{a['app']}@{a['version']}"
            if loaded.get(ref) != a["profile_hash"]:
                changes.append(
                    f"agent {a['agent_key']}: profile {a['profile_hash']} -> {loaded.get(ref)}"
                )
    return changes, checks


class Runner:
    """Runs one experiment's runs with ``concurrency`` tasks over one shared connection."""

    def __init__(
        self,
        conn: reg.Conn,
        config_id: str,
        clients: Mapping[str, AgentClient],
        *,
        runner_id: str | None = None,
        settings: RunnerSettings | None = None,
    ) -> None:
        self.conn = conn
        self.config_id = config_id
        self.clients = clients
        self.runner_id = runner_id or f"{socket.gethostname()}-{os.getpid()}"
        self.settings = settings or RunnerSettings()
        self._inflight = 0
        self._spec: dict[str, Any] = {}
        self._agents: dict[str, reg.Row] = {}
        self._turns: dict[str, list[str]] = {}

    @property
    def _reserve_per_turn(self) -> float:
        calls = self._spec.get("run_options", {}).get("max_model_calls")
        return self.settings.reserve_per_call_usd * (calls or self.settings.default_calls_per_turn)

    async def _load(self) -> int:
        exp = await reg.experiment(self.conn, self.config_id)
        if exp is None:
            raise ValueError(f"no experiment {self.config_id}")
        if exp["status"] in ("stopped", "finished"):
            raise ValueError(f"experiment {self.config_id} is {exp['status']}")
        self._spec = dict(exp["spec"])
        rows = await reg.fetch_all(
            self.conn,
            f"SELECT * FROM {reg.S}.experiment_agents WHERE config_id = %s",
            (self.config_id,),
        )
        self._agents = {str(a["agent_key"]): a for a in rows}
        missing = sorted({str(a["backend"]) for a in rows} - set(self.clients))
        if missing:
            raise ValueError(f"no client for backends: {', '.join(missing)}")
        body = await reg.fetch_one(
            self.conn,
            f"SELECT body FROM {reg.S}.request_sets WHERE ref = %s AND sha256 = %s",
            (exp["request_set"], exp["request_set_sha256"]),
        )
        if body is None:
            raise ValueError("the experiment's request set copy is missing")
        self._turns = {str(r["id"]): list(r["turns"]) for r in body["body"]["requests"]}
        await self.conn.execute(
            f"""UPDATE {reg.S}.experiments SET status = 'running',
                started_at = coalesce(started_at, now()) WHERE config_id = %s""",
            (self.config_id,),
        )
        return int(exp["concurrency"])

    async def run(self) -> dict[str, int]:
        """Run until no run is left to claim; return the run counts per status."""
        concurrency = await self._load()
        tasks = [asyncio.create_task(self._worker(i)) for i in range(concurrency)]
        await asyncio.gather(*tasks)
        counts = await reg.run_counts(self.conn, self.config_id)
        if not counts.get("queued") and not counts.get("claimed"):
            await self.conn.execute(
                f"""UPDATE {reg.S}.experiments SET status = 'finished', finished_at = now()
                    WHERE config_id = %s AND status = 'running'""",
                (self.config_id,),
            )
            await self.conn.execute(
                f"""UPDATE {reg.S}.experiments SET finished_at = coalesce(finished_at, now())
                    WHERE config_id = %s""",
                (self.config_id,),
            )
        return counts

    async def _active(self) -> bool:
        exp = await reg.experiment(self.conn, self.config_id)
        return exp is not None and exp["status"] == "running"

    async def _worker(self, index: int) -> None:
        while await self._active():
            run = await reg.claim_run(
                self.conn, self.config_id, self.runner_id, self.settings.stale_s
            )
            if run is None:
                return
            try:
                await self._run(run)
            except StopExperimentError as exc:
                await reg.stop_experiment(self.conn, self.config_id, str(exc))
                await reg.finish_run(self.conn, run["run_id"], "stopped", str(exc))
            except Exception as exc:  # noqa: BLE001 (a bug must not leave the run claimed)
                log.exception("run %s", run["run_id"])
                await reg.finish_run(
                    self.conn, run["run_id"], "failed", f"runner error: {type(exc).__name__}"
                )

    async def _run(self, run: reg.Row) -> None:
        max_attempts = int(self._spec.get("stop_rules", {}).get("max_attempts_per_run", 3))
        max_infra = int(self._spec.get("stop_rules", {}).get("max_infra_failures", 10))
        latest = await reg.latest_attempt(self.conn, run["run_id"])
        if latest is not None and latest["status"] == "running":
            attempt = int(latest["attempt"])  # resume the open attempt
        else:
            attempt = int(run["attempts"]) + 1
        while True:
            if attempt > max_attempts:
                await reg.finish_run(self.conn, run["run_id"], "failed", "max_attempts")
                return
            outcome, last_status = await self._attempt(run, attempt)
            if outcome is Outcome.RETRY:
                if await reg.infra_failures(self.conn, self.config_id) > max_infra:
                    raise StopExperimentError("max_infra_failures")
                attempt += 1
                continue
            status = {Outcome.DONE: "done", Outcome.FAILED: "failed"}.get(outcome, "stopped")
            await reg.finish_run(self.conn, run["run_id"], status, last_status)
            return

    async def _attempt(self, run: reg.Row, attempt: int) -> tuple[Outcome, str | None]:
        agent = self._agents[str(run["agent_key"])]
        client = self.clients[str(agent["backend"])]
        session_id = f"{run['run_id']}-a{attempt}"
        await reg.open_attempt(self.conn, run["run_id"], attempt, session_id, self.runner_id)
        try:
            outcome, last_status, error = await self._conversation(run, agent, client, session_id)
        except ContractError as exc:
            if exc.http_status == 401:
                await reg.close_attempt(self.conn, session_id, "stopped", exc.code, exc.detail)
                raise StopExperimentError(f"unauthorized: {exc.detail}") from exc
            if exc.code in AGENT_STOPPING_CODES or exc.code in AGENT_STOPPING_404:
                await reg.stop_agent(self.conn, self.config_id, agent["agent_key"], exc.code)
                await reg.close_attempt(self.conn, session_id, "stopped", exc.code, exc.detail)
                return Outcome.STOPPED, exc.code
            await reg.close_attempt(self.conn, session_id, "failed", exc.code, exc.detail)
            return Outcome.FAILED, exc.code
        except BackendUnavailableError as exc:
            await reg.close_attempt(self.conn, session_id, "infra_error", "unavailable", str(exc))
            return Outcome.RETRY, "infra_error"
        except StopExperimentError as exc:
            await reg.close_attempt(self.conn, session_id, "stopped", "experiment", str(exc))
            raise
        await reg.close_attempt(self.conn, session_id, outcome.value, error, None)
        return outcome, last_status

    async def _conversation(
        self, run: reg.Row, agent: reg.Row, client: AgentClient, session_id: str
    ) -> tuple[Outcome, str | None, str | None]:
        app, user_id = str(agent["app"]), str(run["user_id"])
        await client.create_session(app, user_id, session_id)
        run_options = {k: v for k, v in self._spec.get("run_options", {}).items() if v is not None}
        last_status: str | None = None
        for turn_no, message in enumerate(self._turns[str(run["request_id"])], start=1):
            done = await reg.get_turn(self.conn, session_id, turn_no)
            if done is not None and done["finished_at"] is not None:
                last_status = done["status"]
            else:
                if not await self._active():
                    return Outcome.STOPPED, "experiment stopped", "experiment_stopped"
                await self._check_budget()
                last_status = await self._turn(
                    run, client, app, user_id, session_id, turn_no, message, run_options
                )
            if last_status == "infra_error":
                return Outcome.RETRY, last_status, "infra_error"
            if last_status == "error":
                return Outcome.FAILED, last_status, "turn_error"
            if last_status == "budget_blocked":
                await reg.stop_agent(self.conn, self.config_id, agent["agent_key"], last_status)
                return Outcome.STOPPED, last_status, last_status
            if last_status == "turn_timeout":
                return Outcome.FAILED, last_status, last_status
            if last_status not in CONTINUE_STATUSES:
                break  # context_overflow or an unknown status: the conversation cannot go on
        return Outcome.DONE, last_status, None

    async def _check_budget(self) -> None:
        budget = float(self._spec["budget_usd"])
        spent = await reg.spent_usd(self.conn, self.config_id)
        if spent + self._reserve_per_turn * (self._inflight + 1) > budget:
            raise StopExperimentError(f"budget: ${spent:.4f} spent of ${budget:.2f}")

    async def _turn(
        self,
        run: reg.Row,
        client: AgentClient,
        app: str,
        user_id: str,
        session_id: str,
        turn_no: int,
        message: str,
        run_options: dict[str, Any],
    ) -> str | None:
        request_id = f"{session_id}:{turn_no}"
        await reg.start_turn(self.conn, session_id, turn_no, request_id, message)
        self._inflight += 1
        try:
            out = await client.send_turn(
                app=app,
                user_id=user_id,
                session_id=session_id,
                message=message,
                request_id=request_id,
                run_options=run_options,
            )
            job = out["job"]
            await reg.turn_sent(
                self.conn, session_id, turn_no, str(job["job_id"]), str(out["invocation_id"])
            )
            job = await self._wait(client, run, job)
            if job is None:
                await reg.finish_turn(self.conn, session_id, turn_no, status="turn_timeout")
                return "turn_timeout"
            session = await client.get_session(session_id)
            inv: dict[str, Any] = next(
                (
                    i
                    for i in session.get("invocations", [])
                    if i.get("invocation_id") == out["invocation_id"]
                ),
                {},
            )
            status = inv.get("status") or job.get("status")
            await reg.finish_turn(
                self.conn,
                session_id,
                turn_no,
                job_state=job.get("state"),
                status=status,
                status_reason=inv.get("status_reason"),
                steps=inv.get("steps"),
                tool_calls=inv.get("tool_calls"),
                cost_usd=inv.get("cost_usd"),
            )
            return str(status) if status is not None else None
        except ContractError as exc:
            await reg.finish_turn(
                self.conn,
                session_id,
                turn_no,
                http_status=exc.http_status,
                error=f"{exc.code}: {exc.detail}",
            )
            raise
        finally:
            self._inflight -= 1

    async def _wait(
        self, client: AgentClient, run: reg.Row, job: dict[str, Any]
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + self.settings.turn_timeout_s
        while job.get("state") not in FINISHED_JOB_STATES:
            if time.monotonic() > deadline:
                return None
            await asyncio.sleep(self.settings.poll_s)
            with contextlib.suppress(Exception):
                await reg.heartbeat(self.conn, run["run_id"], self.runner_id)
            job = await client.get_job(str(job["job_id"]))
        return job


async def finish_snapshots(
    conn: reg.Conn, config_id: str, fetch: Callable[[str], dict[str, Any]]
) -> list[str]:
    """Take the end snapshots; flag the experiment if any version changed. Returns changes."""
    changes, checks = await environment_changes(conn, config_id, fetch, "start")
    for check in checks.values():
        await reg.record_snapshot(conn, config_id, check, "end")
    await conn.execute(
        f"UPDATE {reg.S}.experiments SET environment_changed = %s WHERE config_id = %s",
        (bool(changes), config_id),
    )
    return changes
