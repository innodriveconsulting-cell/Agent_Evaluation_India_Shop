"""Command line: ``python -m exp_server <command>``.

``validate`` checks a spec; ``migrate`` creates or updates ``exp_v0`` (owner URL from the
shell); ``enqueue`` writes an experiment and its runs; ``run`` runs it; ``status`` shows the
registry; ``report`` (Markdown) and ``runs`` (CSV) say what ran and where its records are;
``audit`` checks every run's record through the agent API.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from exp_server import __version__
from exp_server import registry as reg
from exp_server.audit import audit_experiment
from exp_server.backends import load_backends
from exp_server.client import AgentClient, fetch_health
from exp_server.db import MIGRATE_URL_ENV, URL_ENV, connect, migrate
from exp_server.paths import registry_root
from exp_server.report import build_report, run_rows, runs_csv
from exp_server.runner import Runner, RunnerSettings, environment_changes, finish_snapshots
from exp_server.validate import Validation, validate

BACKENDS_ENV: Final = "EXP_BACKENDS_FILE"
DEFAULT_BACKENDS: Final = Path(__file__).resolve().parents[2] / "backends.yaml"


def _backends_path(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    value = os.environ.get(BACKENDS_ENV, "").strip()
    return Path(value) if value else DEFAULT_BACKENDS


def _env_url(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"{name} is not set")
    return value


def _print_validation(result: Validation) -> int:
    print(result.summary())
    if result.request_set is not None:
        print(f"request set: {result.request_set.ref} sha256 {result.request_set.sha256[:16]}")
    for b in result.backends.values():
        print(
            f"backend {b.name}: {b.url} {b.contract_version}, catalog {b.catalog_version}, "
            f"index {str(b.index_hash)[:8]}, tools {str(b.mcp_tools_sha256)[:8]}"
        )
    for a in result.agents:
        print(f"agent {a.key}: {a.profile_hash}")
    for note in result.notes:
        print(f"note: {note}")
    if result.ok:
        config_id = result.config_id
        print(f"OK{f', config id {config_id}' if config_id else ''}")
        return 0
    print(f"REFUSED: {len(result.errors)} problem(s)", file=sys.stderr)
    for err in result.errors:
        print(f"  - {err}", file=sys.stderr)
    return 1


def _validate(args: argparse.Namespace) -> int:
    result = validate(
        Path(args.spec), _backends_path(args.backends), registry_root(), offline=args.offline
    )
    return _print_validation(result)


async def _migrate(args: argparse.Namespace) -> int:
    conn = await connect(_env_url(MIGRATE_URL_ENV))
    try:
        done = await migrate(conn)
    finally:
        await conn.close()
    print(f"applied: {', '.join(done)}" if done else "up to date")
    return 0


async def _enqueue(args: argparse.Namespace) -> int:
    result = validate(Path(args.spec), _backends_path(args.backends), registry_root())
    if _print_validation(result):
        return 1
    conn = await connect(_env_url(URL_ENV))
    try:
        config_id, created = await reg.enqueue(conn, result)
    finally:
        await conn.close()
    print(f"{'enqueued' if created else 'already enqueued'}: {config_id} ({result.runs} runs)")
    return 0


async def _clients(
    conn: reg.Conn, config_id: str, backends_arg: str | None, clients: dict[str, AgentClient]
) -> str | None:
    """Fill ``clients`` for the experiment's backends; return why not, or None."""
    backends = load_backends(_backends_path(backends_arg))
    agents = await reg.fetch_all(
        conn,
        f"SELECT DISTINCT backend, backend_url FROM {reg.S}.experiment_agents "
        "WHERE config_id = %s",
        (config_id,),
    )
    if not agents:
        return f"no experiment {config_id}"
    for a in agents:
        name = str(a["backend"])
        if name not in backends:
            return f"backend {name} is not in the backends file"
        key = os.environ.get(backends[name].caller_key_env, "").strip()
        if not key:
            return f"{backends[name].caller_key_env} is not set"
        clients[name] = AgentClient(str(a["backend_url"]), key)
    return None


async def _run(args: argparse.Namespace) -> int:
    conn = await connect(_env_url(URL_ENV))
    clients: dict[str, AgentClient] = {}
    try:
        changes, _ = await environment_changes(conn, args.config_id, fetch_health)
        if changes:
            print("REFUSED: the environment changed since enqueue:", file=sys.stderr)
            for change in changes:
                print(f"  - {change}", file=sys.stderr)
            return 1
        problem = await _clients(conn, args.config_id, args.backends, clients)
        if problem:
            print(f"REFUSED: {problem}", file=sys.stderr)
            return 1
        settings = RunnerSettings(poll_s=args.poll_s, stale_s=args.stale_s)
        counts = await Runner(conn, args.config_id, clients, settings=settings).run()
        end_changes = await finish_snapshots(conn, args.config_id, fetch_health)
    finally:
        for client in clients.values():
            await client.aclose()
        await conn.close()
    print("runs: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for change in end_changes:
        print(f"WARNING environment changed during the run: {change}")
    return 0


async def _status(args: argparse.Namespace) -> int:
    conn = await connect(_env_url(URL_ENV))
    try:
        if args.config_id is None:
            rows = await reg.fetch_all(
                conn,
                f"SELECT config_id, name, status, runs_total, created_at FROM {reg.S}.experiments "
                "ORDER BY created_at DESC LIMIT 20",
            )
            for r in rows:
                print(
                    f"{r['config_id']}  {r['status']:<9} {r['runs_total']:>5} runs  "
                    f"{r['name']}  {r['created_at']:%Y-%m-%d %H:%M}"
                )
            return 0
        exp = await reg.experiment(conn, args.config_id)
        if exp is None:
            print(f"no experiment {args.config_id}", file=sys.stderr)
            return 1
        counts = await reg.run_counts(conn, args.config_id)
        spent = await reg.spent_usd(conn, args.config_id)
    finally:
        await conn.close()
    print(f"{exp['config_id']} {exp['name']}: {exp['status']}")
    if exp["stop_reason"]:
        print(f"stop reason: {exp['stop_reason']}")
    print(
        f"runs ({exp['runs_total']}): " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
    )
    print(f"spent: ${spent:.4f} of ${float(exp['budget_usd']):.2f}")
    return 0


def _write_out(text: str, path: str | None) -> None:
    if path:
        Path(path).write_text(text, encoding="utf-8", newline="\n")
        print(f"written: {path}")
    else:
        sys.stdout.write(text)


async def _report(args: argparse.Namespace) -> int:
    conn = await connect(_env_url(URL_ENV))
    try:
        text = await build_report(conn, args.config_id)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        await conn.close()
    _write_out(text, args.out)
    return 0


async def _runs(args: argparse.Namespace) -> int:
    conn = await connect(_env_url(URL_ENV))
    try:
        if await reg.experiment(conn, args.config_id) is None:
            print(f"no experiment {args.config_id}", file=sys.stderr)
            return 1
        rows = await run_rows(conn, args.config_id)
    finally:
        await conn.close()
    _write_out(runs_csv(rows), args.out)
    return 0


async def _audit(args: argparse.Namespace) -> int:
    conn = await connect(_env_url(URL_ENV))
    clients: dict[str, AgentClient] = {}
    try:
        problem = await _clients(conn, args.config_id, args.backends, clients)
        if problem:
            print(f"REFUSED: {problem}", file=sys.stderr)
            return 1
        audit = await audit_experiment(conn, args.config_id, clients)
    finally:
        for client in clients.values():
            await client.aclose()
        await conn.close()
    lines = [audit.summary()]
    for r in audit.runs:
        for p in r.problems:
            lines.append(f"  {r.run_id} {r.session_id}: {p}")
    lines.append("OK" if audit.ok else "PROBLEMS FOUND")
    _write_out("\n".join(lines) + "\n", args.out)
    return 0 if audit.ok else 1


def build_parser() -> argparse.ArgumentParser:
    """The argument parser."""
    parser = argparse.ArgumentParser(prog="exp_server", description=__doc__)
    parser.add_argument("--version", action="version", version=f"exp-server {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    backends_help = f"backends file (default ${BACKENDS_ENV} or backends.yaml)"

    p = sub.add_parser("validate", help="check a spec before it starts (exit 1 if refused)")
    p.add_argument("spec", help="path to the experiment spec (YAML)")
    p.add_argument("--backends", help=backends_help)
    p.add_argument("--offline", action="store_true", help="files only, no /health calls")
    p.set_defaults(func=_validate)

    p = sub.add_parser("migrate", help=f"create or update exp_v0 (URL in ${MIGRATE_URL_ENV})")
    p.set_defaults(func=_migrate)

    p = sub.add_parser("enqueue", help=f"validate, then write the experiment (${URL_ENV})")
    p.add_argument("spec", help="path to the experiment spec (YAML)")
    p.add_argument("--backends", help=backends_help)
    p.set_defaults(func=_enqueue)

    p = sub.add_parser("run", help="run an enqueued experiment until no run is left")
    p.add_argument("config_id")
    p.add_argument("--backends", help=backends_help)
    p.add_argument("--poll-s", type=float, default=2.0, help="job poll interval (default 2)")
    p.add_argument(
        "--stale-s",
        type=float,
        default=300.0,
        help="claim a run again when its heartbeat is this old (default 300; after a crash)",
    )
    p.set_defaults(func=_run)

    p = sub.add_parser("status", help="experiments, or one experiment's runs and spend")
    p.add_argument("config_id", nargs="?")
    p.set_defaults(func=_status)

    p = sub.add_parser("report", help="what ran and where the records are (Markdown)")
    p.add_argument("config_id")
    p.add_argument("--out", help="write to this file instead of stdout")
    p.set_defaults(func=_report)

    p = sub.add_parser("runs", help="one row per run with its session and invocation ids (CSV)")
    p.add_argument("config_id")
    p.add_argument("--out", help="write to this file instead of stdout")
    p.set_defaults(func=_runs)

    p = sub.add_parser("audit", help="check every run's record through the agent API")
    p.add_argument("config_id")
    p.add_argument("--backends", help=backends_help)
    p.add_argument("--out", help="write to this file instead of stdout")
    p.set_defaults(func=_audit)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # not one line per poll
    args = build_parser().parse_args(argv)
    result = args.func(args)
    if not asyncio.iscoroutine(result):
        code: int = result
        return code
    # psycopg's async connections need a selector loop on Windows (the host CLI).
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    code = asyncio.run(result, loop_factory=factory)
    return code
