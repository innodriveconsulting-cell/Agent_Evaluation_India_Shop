"""The experiment registry in ``exp_v0``: enqueue, claim, and the rows the runner writes.

Every statement is a single autocommit statement except enqueue (one transaction), so one
connection can be shared by the runner's tasks.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from exp_server.db import SCHEMA
from exp_server.matrix import PlannedRun, expand
from exp_server.validate import Validation

Conn = psycopg.AsyncConnection[Any]
Row = dict[str, Any]
S: Final = SCHEMA


async def fetch_one(conn: Conn, sql: str, params: Sequence[Any] = ()) -> Row | None:
    """One row as a dict, or None."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return await cur.fetchone()


async def fetch_all(conn: Conn, sql: str, params: Sequence[Any] = ()) -> list[Row]:
    """All rows as dicts."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return await cur.fetchall()


def snapshot_values(check: Any) -> tuple[Any, ...]:
    """The version columns of an environment snapshot, from a ``BackendCheck``."""
    return (
        check.contract_version,
        check.backend_version,
        check.catalog_version,
        check.index_hash,
        check.mcp_tools_sha256,
    )


async def enqueue(conn: Conn, validation: Validation) -> tuple[str, bool]:
    """Write a valid experiment and its runs; return (config id, created). Idempotent."""
    spec, loaded, config_id = validation.spec, validation.request_set, validation.config_id
    if spec is None or loaded is None or config_id is None or not validation.ok:
        raise ValueError("enqueue needs a valid experiment checked against its backends")
    if await fetch_one(conn, f"SELECT 1 FROM {S}.experiments WHERE config_id = %s", (config_id,)):
        return config_id, False
    runs: list[PlannedRun] = expand(validation)
    async with conn.transaction():
        await conn.execute(
            f"""INSERT INTO {S}.experiments (config_id, name, description, spec, spec_path,
                mode, user_source, request_set, request_set_sha256, repeats, seed, concurrency,
                budget_usd, runs_total)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                config_id,
                spec.name,
                spec.description,
                Jsonb(spec.model_dump(mode="json")),
                str(validation.spec_path),
                spec.mode,
                spec.user_source,
                loaded.ref,
                loaded.sha256,
                spec.repeats,
                spec.seed,
                spec.concurrency,
                spec.budget_usd,
                len(runs),
            ),
        )
        await conn.execute(
            f"""INSERT INTO {S}.request_sets (ref, sha256, body) VALUES (%s, %s, %s)
                ON CONFLICT DO NOTHING""",
            (loaded.ref, loaded.sha256, Jsonb(loaded.data.model_dump(mode="json"))),
        )
        for agent in validation.agents:
            backend = validation.backends[agent.backend]
            await conn.execute(
                f"""INSERT INTO {S}.experiment_agents (config_id, agent_key, backend,
                    backend_url, records_schema, app, version, profile_hash)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    config_id,
                    agent.key,
                    agent.backend,
                    backend.url,
                    backend.records_schema,
                    agent.app,
                    agent.version,
                    agent.profile_hash,
                ),
            )
        for check in validation.backends.values():
            await record_snapshot(conn, config_id, check, "start")
        async with conn.cursor() as cur:
            await cur.executemany(
                f"""INSERT INTO {S}.runs (run_id, config_id, position, agent_key, request_id,
                    repeat_index, user_id, turns_planned, request_meta)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    (
                        r.run_id,
                        config_id,
                        r.position,
                        r.agent_key,
                        r.request_id,
                        r.repeat_index,
                        r.user_id,
                        len(r.turns),
                        Jsonb(r.meta),
                    )
                    for r in runs
                ],
            )
    return config_id, True


async def record_snapshot(conn: Conn, config_id: str, check: Any, phase: str) -> None:
    """Store one backend's ``/health`` for a phase (start or end; end may be rewritten)."""
    await conn.execute(
        f"""INSERT INTO {S}.environment_snapshots (config_id, backend, phase, health,
            contract_version, backend_version, catalog_version, index_hash, mcp_tools_sha256)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (config_id, backend, phase) DO UPDATE SET health = EXCLUDED.health,
              contract_version = EXCLUDED.contract_version,
              backend_version = EXCLUDED.backend_version,
              catalog_version = EXCLUDED.catalog_version, index_hash = EXCLUDED.index_hash,
              mcp_tools_sha256 = EXCLUDED.mcp_tools_sha256, taken_at = now()""",
        (config_id, check.name, phase, Jsonb(check.health), *snapshot_values(check)),
    )


async def claim_run(conn: Conn, config_id: str, runner_id: str, stale_s: float) -> Row | None:
    """Claim the next run (queued, or claimed with a stale heartbeat) of an active agent."""
    return await fetch_one(
        conn,
        f"""UPDATE {S}.runs r SET status = 'claimed', claimed_by = %s, claimed_at = now(),
                heartbeat_at = now()
            WHERE r.run_id = (
              SELECT x.run_id FROM {S}.runs x
              JOIN {S}.experiment_agents a USING (config_id, agent_key)
              WHERE x.config_id = %s AND a.status = 'active'
                AND (x.status = 'queued' OR (x.status = 'claimed'
                     AND x.heartbeat_at < now() - make_interval(secs => %s)))
              ORDER BY x.position LIMIT 1 FOR UPDATE OF x SKIP LOCKED)
            RETURNING r.*""",
        (runner_id, config_id, stale_s),
    )


async def heartbeat(conn: Conn, run_id: str, runner_id: str) -> None:
    """Keep a claimed run ours."""
    await conn.execute(
        f"UPDATE {S}.runs SET heartbeat_at = now() WHERE run_id = %s AND claimed_by = %s",
        (run_id, runner_id),
    )


async def finish_run(conn: Conn, run_id: str, status: str, last_status: str | None) -> None:
    """Close a run (done, failed or stopped)."""
    await conn.execute(
        f"""UPDATE {S}.runs SET status = %s, last_status = %s, finished_at = now(),
            claimed_by = NULL WHERE run_id = %s""",
        (status, last_status, run_id),
    )


async def latest_attempt(conn: Conn, run_id: str) -> Row | None:
    """The run's last attempt."""
    return await fetch_one(
        conn,
        f"SELECT * FROM {S}.attempts WHERE run_id = %s ORDER BY attempt DESC LIMIT 1",
        (run_id,),
    )


async def open_attempt(
    conn: Conn, run_id: str, attempt: int, session_id: str, runner_id: str
) -> None:
    """Start (or, on resume, keep) an attempt and point the run at its session."""
    await conn.execute(
        f"""INSERT INTO {S}.attempts (session_id, run_id, attempt, runner_id)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (session_id) DO UPDATE SET runner_id = EXCLUDED.runner_id""",
        (session_id, run_id, attempt, runner_id),
    )
    await conn.execute(
        f"UPDATE {S}.runs SET attempts = %s, last_session_id = %s WHERE run_id = %s",
        (attempt, session_id, run_id),
    )


async def close_attempt(
    conn: Conn, session_id: str, status: str, error_class: str | None, detail: str | None
) -> None:
    """End an attempt."""
    await conn.execute(
        f"""UPDATE {S}.attempts SET status = %s, error_class = %s, error_detail = %s,
            ended_at = now() WHERE session_id = %s""",
        (status, error_class, detail, session_id),
    )


async def get_turn(conn: Conn, session_id: str, turn_no: int) -> Row | None:
    """One sent turn."""
    return await fetch_one(
        conn,
        f"SELECT * FROM {S}.attempt_turns WHERE session_id = %s AND turn_no = %s",
        (session_id, turn_no),
    )


async def start_turn(
    conn: Conn, session_id: str, turn_no: int, request_id: str, message: str
) -> None:
    """Record a turn before it is sent (resume knows it may have been received)."""
    await conn.execute(
        f"""INSERT INTO {S}.attempt_turns (session_id, turn_no, request_id, message)
            VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""",
        (session_id, turn_no, request_id, message),
    )


async def turn_sent(
    conn: Conn, session_id: str, turn_no: int, job_id: str, invocation_id: str
) -> None:
    """The backend accepted the turn."""
    await conn.execute(
        f"""UPDATE {S}.attempt_turns SET job_id = %s, invocation_id = %s, job_state = 'queued'
            WHERE session_id = %s AND turn_no = %s""",
        (job_id, invocation_id, session_id, turn_no),
    )


async def finish_turn(conn: Conn, session_id: str, turn_no: int, **values: Any) -> None:
    """How the turn ended (job state, status, cost, or the error)."""
    allowed = {
        "job_state",
        "status",
        "status_reason",
        "steps",
        "tool_calls",
        "cost_usd",
        "http_status",
        "error",
    }
    unknown = set(values) - allowed
    if unknown:
        raise ValueError(f"unknown turn columns: {sorted(unknown)}")
    cols = ", ".join(f"{k} = %s" for k in values)
    await conn.execute(
        f"""UPDATE {S}.attempt_turns SET {cols}, finished_at = now()
            WHERE session_id = %s AND turn_no = %s""",
        (*values.values(), session_id, turn_no),
    )


async def spent_usd(conn: Conn, config_id: str) -> float:
    """Cost of the experiment's finished turns so far."""
    row = await fetch_one(
        conn,
        f"""SELECT coalesce(sum(t.cost_usd), 0) AS spent FROM {S}.attempt_turns t
            JOIN {S}.attempts a USING (session_id) JOIN {S}.runs r USING (run_id)
            WHERE r.config_id = %s""",
        (config_id,),
    )
    return float(row["spent"]) if row else 0.0


async def infra_failures(conn: Conn, config_id: str) -> int:
    """Attempts that ended as infra_error."""
    row = await fetch_one(
        conn,
        f"""SELECT count(*) AS n FROM {S}.attempts a JOIN {S}.runs r USING (run_id)
            WHERE r.config_id = %s AND a.status = 'infra_error'""",
        (config_id,),
    )
    return int(row["n"]) if row else 0


async def stop_agent(conn: Conn, config_id: str, agent_key: str, reason: str) -> None:
    """Stop an agent: its queued runs will not start."""
    await conn.execute(
        f"""UPDATE {S}.experiment_agents SET status = 'stopped', stop_reason = %s
            WHERE config_id = %s AND agent_key = %s AND status = 'active'""",
        (reason, config_id, agent_key),
    )
    await conn.execute(
        f"""UPDATE {S}.runs SET status = 'stopped', last_status = %s, finished_at = now()
            WHERE config_id = %s AND agent_key = %s AND status = 'queued'""",
        (f"agent stopped: {reason}", config_id, agent_key),
    )


async def stop_experiment(conn: Conn, config_id: str, reason: str) -> None:
    """Stop the experiment: no new run starts; running turns stop at their next turn."""
    await conn.execute(
        f"""UPDATE {S}.experiments SET status = 'stopped', stop_reason = %s
            WHERE config_id = %s AND status IN ('queued', 'running')""",
        (reason, config_id),
    )
    await conn.execute(
        f"""UPDATE {S}.runs SET status = 'stopped', last_status = %s, finished_at = now()
            WHERE config_id = %s AND status = 'queued'""",
        (f"experiment stopped: {reason}", config_id),
    )


async def experiment(conn: Conn, config_id: str) -> Row | None:
    """The experiment row."""
    return await fetch_one(
        conn, f"SELECT * FROM {S}.experiments WHERE config_id = %s", (config_id,)
    )


async def run_counts(conn: Conn, config_id: str) -> dict[str, int]:
    """Runs per status."""
    rows = await fetch_all(
        conn,
        f"SELECT status, count(*) AS n FROM {S}.runs WHERE config_id = %s GROUP BY status",
        (config_id,),
    )
    return {str(r["status"]): int(r["n"]) for r in rows}
