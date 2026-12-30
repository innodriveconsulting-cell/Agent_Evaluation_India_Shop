"""Settings read once from the environment."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .constants import CATALOG_VERSION, DB_SCHEMA


@dataclass(frozen=True)
class Settings:
    """Server and build settings. ``database_url`` is never printed (``repr=False``)."""

    database_url: str = field(repr=False)
    schema: str = DB_SCHEMA
    catalog_version: str = CATALOG_VERSION
    index_root: Path = Path("index")
    k1: float = 1.2
    b: float = 0.5  # decided 2026-10-17 from docs/bm25_param_study.md
    condition: str = "baseline"
    host: str = "0.0.0.0"  # noqa: S104 (inside the container; compose publishes 127.0.0.1 only)
    port: int = 8000
    allowed_hosts: tuple[str, ...] = ("127.0.0.1:*", "localhost:*", "ucp-mcp:*")
    pool_max: int = 4
    token: str = field(default="", repr=False)  # UCP_MCP_TOKEN: bearer token, for the tunnel
    cues_file: Path | None = None  # UCP_CUES_FILE: cue catalogue (docs/conditions.md)

    @property
    def index_dir(self) -> Path:
        """Directory of the index artifact for the configured catalog version."""
        return self.index_root / self.catalog_version

    @property
    def tls_mode(self) -> str:
        """The ``sslmode`` of the connection string (``"prefer"`` when it is not given)."""
        return tls_mode(self.database_url)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Build settings from environment variables (``UCP_*`` and ``DATABASE_URL``)."""
        env = os.environ if env is None else env
        url = env.get("DATABASE_URL", "").strip()
        if not url:
            raise SystemExit("DATABASE_URL is not set (put it in ucp-mcp/.env)")
        hosts = env.get("UCP_ALLOWED_HOSTS")
        cues = env.get("UCP_CUES_FILE", "").strip()
        return cls(
            database_url=url,
            token=env.get("UCP_MCP_TOKEN", "").strip(),
            cues_file=Path(cues) if cues else None,
            schema=env.get("UCP_DB_SCHEMA", DB_SCHEMA),
            catalog_version=env.get("UCP_CATALOG_VERSION", CATALOG_VERSION),
            index_root=Path(env.get("UCP_INDEX_ROOT", "index")),
            k1=float(env.get("UCP_BM25_K1", "1.2")),
            b=float(env.get("UCP_BM25_B", "0.5")),
            condition=env.get("UCP_CONDITION", "baseline"),
            host=env.get("UCP_HOST", "0.0.0.0"),  # noqa: S104
            port=int(env.get("UCP_PORT", "8000")),
            allowed_hosts=tuple(h.strip() for h in hosts.split(","))
            if hosts
            else cls.allowed_hosts,
        )


STRONG_TLS_MODES = ("verify-full",)


def tls_mode(url: str) -> str:
    """``sslmode`` from a URL or keyword/value connection string; ``"prefer"`` when absent.

    Only ``verify-full`` checks that the server certificate belongs to the host named in the
    connection string, so only it protects against a man-in-the-middle (libpq docs, table
    "SSL Mode Descriptions"). The server logs ``tls_mode_weak`` for anything else.
    """
    if "://" in url:
        values = parse_qs(urlsplit(url).query).get("sslmode", [])
        return values[-1] if values else "prefer"
    match = re.search(r"\bsslmode\s*=\s*'?([a-z-]+)", url)
    return match.group(1) if match else "prefer"
