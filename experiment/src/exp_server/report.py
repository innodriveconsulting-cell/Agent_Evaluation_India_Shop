"""What ran and where its records are: the run list (CSV) and the experiment report (Markdown).

Both are built from ``exp_v0`` only, on demand, so they can be printed again at any time;
neither is stored. The run list is the view ``exp_v0.x_runs`` exported as CSV: one row per
run with the session of its last attempt (the one to analyse: earlier attempts ended in an
infrastructure failure), every session id it used, the invocation id of each turn and how
each turn ended. The report counts runs per agent, per
request and per status, gives spend, failures and the environment versions, and says how to
read a run's records in the backend schema.
"""

from __future__ import annotations

import csv
import io
import json
from collections import Counter, defaultdict
from typing import Any, Final

from exp_server import registry as reg
from exp_server.validate import run_count

RUN_COLUMNS: Final = (
    "run_id",
    "position",
    "agent_key",
    "backend",
    "records_schema",
    "app",
    "version",
    "profile_hash",
    "request_id",
    "repeat_index",
    "user_id",
    "status",
    "last_status",
    "attempts",
    "session_id",
    "all_session_ids",
    "turns_planned",
    "turns_sent",
    "invocation_ids",
    "turn_statuses",
    "cost_usd",
    "cost_usd_all_attempts",
    "finished_at",
    "request_meta",
)

# The view x_runs (sql/exp_v0/0002_views.sql) holds the join; this only selects from it.
_RUNS_SQL: Final = (
    f"SELECT {', '.join(RUN_COLUMNS)} FROM {reg.S}.x_runs WHERE config_id = %s ORDER BY position"
)


async def run_rows(conn: reg.Conn, config_id: str) -> list[reg.Row]:
    """One row per run, in run order (from the view ``exp_v0.x_runs``)."""
    return await reg.fetch_all(conn, _RUNS_SQL, (config_id,))


def runs_csv(rows: list[reg.Row]) -> str:
    """The run list as CSV (``request_meta`` as JSON, lists joined with ``;``)."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=RUN_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        values = {k: row.get(k) for k in RUN_COLUMNS}
        values["request_meta"] = json.dumps(row.get("request_meta") or {}, sort_keys=True)
        for key in ("cost_usd", "cost_usd_all_attempts"):
            values[key] = "" if row.get(key) is None else f"{float(row[key]):.6f}"
        if row.get("finished_at") is not None:
            values["finished_at"] = row["finished_at"].isoformat()
        writer.writerow({k: "" if v is None else v for k, v in values.items()})
    return out.getvalue()


def _money(value: Any) -> str:
    return f"${float(value or 0):.4f}"


def _table(header: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return lines


def _statuses(counter: Counter[str]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counter.items())) or "none"


async def build_report(conn: reg.Conn, config_id: str) -> str:
    """The experiment report as Markdown."""
    exp = await reg.experiment(conn, config_id)
    if exp is None:
        raise ValueError(f"no experiment {config_id}")
    spec: dict[str, Any] = exp["spec"]
    agents = await reg.fetch_all(
        conn,
        f"SELECT * FROM {reg.S}.experiment_agents WHERE config_id = %s ORDER BY agent_key",
        (config_id,),
    )
    snaps = await reg.fetch_all(
        conn,
        f"""SELECT * FROM {reg.S}.environment_snapshots WHERE config_id = %s
            ORDER BY backend, phase DESC""",
        (config_id,),
    )
    rows = await run_rows(conn, config_id)
    requests = sorted({str(r["request_id"]) for r in rows})
    run_status = Counter(str(r["status"]) for r in rows)
    turn_status: Counter[str] = Counter()
    for r in rows:
        turn_status.update(s for s in (r["turn_statuses"] or "").split(";") if s)
    spent = sum(float(r["cost_usd_all_attempts"] or 0) for r in rows)

    out = [f"# Experiment {exp['name']}", ""]
    out += [
        f"- Config id: `{config_id}`",
        f"- Status: **{exp['status']}**"
        + (f" ({exp['stop_reason']})" if exp["stop_reason"] else ""),
        f"- Created {exp['created_at']:%Y-%m-%d %H:%M} UTC"
        + (f", started {exp['started_at']:%Y-%m-%d %H:%M}" if exp["started_at"] else "")
        + (f", finished {exp['finished_at']:%Y-%m-%d %H:%M}" if exp["finished_at"] else ""),
        f"- Spec: `{exp['spec_path']}`; requests `{exp['request_set']}` "
        f"(sha256 `{exp['request_set_sha256'][:16]}`)",
        "",
        f"**{run_count(exp['runs_total'], len(requests), len(agents), exp['repeats'])}** "
        f"({exp['mode']}, {exp['user_source']}); "
        f"runs: {_statuses(run_status)}; turns of last attempts: {_statuses(turn_status)}; "
        f"spent (all attempts) {_money(spent)} of ${float(exp['budget_usd']):.2f}.",
        "",
    ]
    if spec.get("description"):
        out += [spec["description"], ""]

    out += ["## Agents", ""]
    by_agent: dict[str, list[reg.Row]] = defaultdict(list)
    for r in rows:
        by_agent[str(r["agent_key"])].append(r)
    table = []
    for a in agents:
        mine = by_agent[str(a["agent_key"])]
        status = Counter(str(r["status"]) for r in mine)
        turns: Counter[str] = Counter()
        for r in mine:
            turns.update(s for s in (r["turn_statuses"] or "").split(";") if s)
        table.append(
            [
                f"`{a['agent_key']}`",
                f"`{a['profile_hash']}`",
                a["status"] + (f" ({a['stop_reason']})" if a["stop_reason"] else ""),
                _statuses(status),
                _statuses(turns),
                _money(sum(float(r["cost_usd_all_attempts"] or 0) for r in mine)),
            ]
        )
    out += _table(["Agent", "Profile hash", "Agent status", "Runs", "Turns", "Cost"], table)

    out += ["", "## Requests", ""]
    table = []
    for request_id in requests:
        mine = [r for r in rows if r["request_id"] == request_id]
        table.append([request_id, len(mine), _statuses(Counter(str(r["status"]) for r in mine))])
    out += _table(["Request", "Runs", "Status"], table)

    problems = [r for r in rows if r["status"] != "done" or int(r["attempts"] or 0) > 1]
    out += ["", "## Runs not done, or retried", ""]
    if problems:
        out += _table(
            ["Run", "Agent", "Request", "Repeat", "Status", "Why", "Attempts", "Session"],
            [
                [
                    f"`{r['run_id']}`",
                    f"`{r['agent_key']}`",
                    r["request_id"],
                    r["repeat_index"],
                    r["status"],
                    r["last_status"] or "",
                    r["attempts"],
                    f"`{r['session_id']}`" if r["session_id"] else "",
                ]
                for r in problems
            ],
        )
    else:
        out.append("None: every run finished on its first attempt.")

    out += ["", "## Environment", ""]
    changed = exp["environment_changed"]
    out.append(
        {
            True: "**Changed during the experiment** (compare start and end below).",
            False: "Unchanged from start to end.",
            None: "No end snapshot yet.",
        }[changed]  # fmt: skip
    )
    out.append("")
    schemas = {str(a["backend"]): a["records_schema"] for a in agents}
    urls = {str(a["backend"]): a["backend_url"] for a in agents}
    out += _table(
        [
            "Backend",
            "Phase",
            "URL",
            "Records",
            "Contract",
            "Backend version",
            "Catalog",
            "Index",
            "Tools",
        ],  # fmt: skip
        [
            [
                s["backend"],
                s["phase"],
                urls.get(str(s["backend"]), ""),
                schemas.get(str(s["backend"])) or "?",
                s["contract_version"],
                s["backend_version"],
                s["catalog_version"],
                f"`{str(s['index_hash'])[:12]}`",
                f"`{str(s['mcp_tools_sha256'])[:12]}`",
            ]
            for s in snaps
        ],
    )

    out += ["", "## Where the records are", ""]
    out += [
        "Each run's last attempt is one session in its backend's schema (column `session_id` "
        "of the run list, `exp_server runs " + config_id + "`); each turn is an invocation "
        "(`invocation_ids`, in turn order). Earlier attempts (`all_session_ids`) ended in an "
        "infrastructure failure. Read them as `exp_reader`:",
        "",
        "```sql",
    ]
    for schema in sorted({s for s in schemas.values() if s}) or ["<records schema>"]:
        where = "WHERE session_id = '<session_id>'"
        out += [
            f"-- {schema}",
            f"SELECT * FROM {schema}.x_sessions     {where};",
            f"SELECT * FROM {schema}.x_invocations  {where} ORDER BY turn_no;",
            f"SELECT * FROM {schema}.x_events       {where} ORDER BY seq;",
            f"SELECT * FROM {schema}.x_raw_payloads WHERE ref = '<raw_ref from an event>';",
        ]
    out += ["```", ""]
    return "\n".join(out)
