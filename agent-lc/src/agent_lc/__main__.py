"""Command line of the LangChain backend: ``python -m agent_lc <command>``.

    serve --workers N   API and a worker with N slots in one process
    api                 the API only
    worker              a worker only
    migrate             apply agent-lc/sql/<AGENT_SCHEMA>/, then LangGraph's own checkpointer
                        tables (the library's ``setup()``) in the same schema
    caller create NAME  create a caller key (printed once)
    check-session ID..  check what sessions left in the database (trajectory complete and in
                        order, raw bodies restored to their sha256, checkpoints, cost)
    export-contract [DIR]  write contract/agent-contract@2/{openapi,events.schema}.json

The service code (API, queue, worker, store) is this backend's own (``agent_lc.service``),
with its engine and schema (default ``agent_lc_v1``, set ``AGENT_SCHEMA`` to change it).
Connection strings come from the environment only and are never printed.
"""

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any

from agent_lc import BACKEND, BACKEND_VERSION, SCHEMA_DEFAULT

SQL_ROOT = Path(__file__).resolve().parents[2] / "sql"


def runtime() -> Any:
    """The runtime with this backend's name, version and engine."""
    from agent_lc.engine import LangGraphEngine
    from agent_lc.service.config import Settings
    from agent_lc.service.runtime import Runtime

    return Runtime.load(
        Settings.from_env(),
        backend=BACKEND,
        backend_version=BACKEND_VERSION,
        engine_class=LangGraphEngine,
    )


def _serve(host: str, port: int, workers: int) -> int:
    import uvicorn

    from agent_lc.service.api import create_app

    app = create_app(runtime(), worker_slots=workers)
    uvicorn.run(app, host=host, port=port, log_level="info", access_log=False)
    return 0


async def _worker() -> int:
    from agent_lc.service.worker import Worker, install_signal_handlers

    worker = Worker(runtime())
    install_signal_handlers(worker)
    turns = await worker.run()
    print(f"worker stopped after {turns} turns", flush=True)
    return 0


async def _migrate() -> int:
    from agent_lc.service.db import MIGRATE_URL_ENV, URL_ENV, connect
    from agent_lc.service.migrate import migrate

    schema = os.environ["AGENT_SCHEMA"]
    url = os.environ.get(MIGRATE_URL_ENV, "").strip() or os.environ.get(URL_ENV, "").strip()
    if not url:
        print(f"{URL_ENV} (or {MIGRATE_URL_ENV}) is not set", file=sys.stderr)
        return 2
    conn = await connect(url)
    try:
        applied = await migrate(conn, schema=schema, root=SQL_ROOT)
    finally:
        await conn.close()
    print(f"{schema} applied: {', '.join(applied) or 'nothing (up to date)'}")
    await setup_checkpointer(url, schema)
    print(f"{schema}: LangGraph checkpointer tables set up by the library")
    return 0


async def setup_checkpointer(url: str, schema: str) -> None:
    """Let LangGraph create (or migrate) its own checkpointer tables in ``schema``."""
    import psycopg
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row

    async with await psycopg.AsyncConnection.connect(
        url,
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
        options=f"-c search_path={schema}",
    ) as conn:
        await AsyncPostgresSaver(conn).setup()


async def _caller(name: str, note: str | None) -> int:
    from agent_lc.service.config import Settings
    from agent_lc.service.db import connect
    from agent_lc.service.store import create_caller

    settings = Settings.from_env()
    conn = await connect(settings.database_url)
    try:
        key = await create_caller(conn, schema=settings.schema, caller_id=name, note=note)
    finally:
        await conn.close()
    print(f"caller {name} created. Its key (shown once, store it safely):\n{key}")
    return 0


CONTRACT_DIR = Path(__file__).resolve().parents[3] / "contract" / "agent-contract@2"


def contract_files() -> dict[str, str]:
    """The contract's generated files: the OpenAPI document and the event JSON Schema."""
    import json

    from agent_lc.common.registry import load_registry
    from agent_lc.service import CONTRACT_VERSION
    from agent_lc.service.api import create_app
    from agent_lc.service.config import Settings
    from agent_lc.service.events import PAYLOADS, AgentEvent
    from agent_lc.service.profiles import ProfileSet
    from agent_lc.service.runtime import Runtime

    registry = load_registry()
    rt = Runtime.load(
        Settings(database_url="postgresql://unused/unused"),
        registry=registry,
        profiles=ProfileSet.load(registry),
        backend=BACKEND,
        backend_version=BACKEND_VERSION,
    )
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": f"{CONTRACT_VERSION} events",
        "envelope": AgentEvent.model_json_schema(),
        "payloads": {k.value: m.model_json_schema() for k, m in PAYLOADS.items()},
    }

    def dump(obj: Any) -> str:
        return json.dumps(obj, indent=2, sort_keys=True) + "\n"

    return {"openapi.json": dump(create_app(rt).openapi()), "events.schema.json": dump(schema)}


def _export_contract(target: Path) -> int:
    target.mkdir(parents=True, exist_ok=True)
    for name, text in contract_files().items():
        (target / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {target / name}")
    return 0


def _logging() -> None:
    """One line per turn and per recovery; HTTP client request lines stay quiet."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    for name in ("httpx", "httpx2", "httpcore", "mcp", "openai", "anthropic", "google_genai"):
        logging.getLogger(name).setLevel(logging.WARNING)


async def _check(session_ids: list[str]) -> int:
    from agent_lc.check import run
    from agent_lc.service.config import Settings

    settings = Settings.from_env()
    return await run(settings.database_url, settings.schema, session_ids)


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    os.environ.setdefault("AGENT_SCHEMA", SCHEMA_DEFAULT)
    parser = argparse.ArgumentParser(prog="agent-lc", description="LangChain agent backend")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "api"):
        p = sub.add_parser(name)
        p.add_argument("--host", default="0.0.0.0")  # noqa: S104 (inside the container)
        p.add_argument("--port", type=int, default=8000)
        if name == "serve":
            p.add_argument("--workers", type=int, default=2)
    sub.add_parser("worker")
    sub.add_parser("migrate")
    caller = sub.add_parser("caller")
    caller_sub = caller.add_subparsers(dest="action", required=True)
    create = caller_sub.add_parser("create")
    create.add_argument("name")
    create.add_argument("--note")
    check = sub.add_parser("check-session")
    check.add_argument("session_ids", nargs="+")
    export = sub.add_parser("export-contract")
    export.add_argument("target", nargs="?", default=str(CONTRACT_DIR))
    args = parser.parse_args(argv)
    if args.command == "export-contract":
        return _export_contract(Path(args.target))
    _logging()
    if args.command == "serve":
        return _serve(args.host, args.port, args.workers)
    if args.command == "api":
        return _serve(args.host, args.port, 0)
    if args.command == "worker":
        return asyncio.run(_worker())
    if args.command == "migrate":
        return asyncio.run(_migrate())
    if args.command == "caller":
        return asyncio.run(_caller(args.name, args.note))
    if args.command == "check-session":
        return asyncio.run(_check(args.session_ids))
    return 2


if __name__ == "__main__":
    sys.exit(main())
