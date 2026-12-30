"""Command line: ``python -m ucp_mcp <command>``.

Commands:
  serve          verify (build the index if missing) and serve MCP at /mcp
  build-index    build index/<catalog_version>/ from the database
  check          run every startup check, print the manifest summary, exit
  golden         record or check the golden requests against a running server
  sample-check   seeded lookup/get_product sample against a running server
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from .config import STRONG_TLS_MODES, Settings
from .errors import StartupCheckError
from .logging_setup import configure, log_event, set_secret


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ucp_mcp", description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="verify and serve")
    build = sub.add_parser("build-index", help="build the index artifact")
    build.add_argument("--out", type=Path, help="index root (default UCP_INDEX_ROOT)")
    sub.add_parser("check", help="startup checks only")
    golden = sub.add_parser("golden", help="golden requests")
    golden.add_argument("action", choices=("record", "check"))
    golden.add_argument("--url", default="http://ucp-mcp:8000/mcp")
    golden.add_argument("--repeat", type=int, default=1)
    golden.add_argument("--dir", type=Path, default=Path("tests/golden"))
    sample = sub.add_parser("sample-check", help="seeded lookup sample")
    sample.add_argument("--url", default="http://ucp-mcp:8000/mcp")
    sample.add_argument("--seed", type=int, default=20261016)
    sample.add_argument("--size", type=int, default=1000)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command; returns the process exit code."""
    args = _parser().parse_args(argv)
    configure()
    try:
        return _run(args)
    except StartupCheckError as exc:
        log_event("startup_check_failed", error=str(exc))
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


def _settings() -> Settings:
    """Read the settings and register the connection string for redaction everywhere."""
    settings = Settings.from_env()
    set_secret(settings.database_url)
    if settings.tls_mode not in STRONG_TLS_MODES:
        log_event(
            "tls_mode_weak",
            sslmode=settings.tls_mode,
            advice="use sslmode=verify-full&sslrootcert=system (docs/ucp_mcp_server.md)",
        )
    return settings


def _run(args: argparse.Namespace) -> int:
    if args.command == "golden":
        from .golden.runner import run_golden

        return run_golden(args.action, args.url, args.dir, args.repeat)
    settings = _settings()
    if args.command == "sample-check":
        from .golden.sample import run_sample

        return run_sample(args.url, settings, args.seed, args.size)
    if args.command == "build-index":
        from .catalog.db import Database
        from .index.builder import build_index

        db = Database(settings.database_url)
        db.open()
        manifest = build_index(settings, db, args.out)
        print(f"OK index_hash={manifest['index_hash']} docs={manifest['doc_count']}")
        return 0
    from .server.runtime import prepare

    runtime = prepare(settings, build_if_missing=args.command == "serve")
    if args.command == "check":
        index_hash = runtime.manifest["index_hash"]
        print(f"OK catalog_version={settings.catalog_version} index_hash={index_hash}")
        return 0
    from .server.app import serve

    serve(runtime)
    return 0


if __name__ == "__main__":
    sys.exit(main())
