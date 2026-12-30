# First copied on 2026-11-02 from agent/src/agent_server/config.py (commit 68cdd32).
"""Settings from the environment (workers are stateless: everything comes from here).

AGENT_DATABASE_URL        the backend's database (role agent_lc_rw, pooled endpoint)
AGENT_SCHEMA              default agent_lc_v1
AGENT_WORKER_ID           default: host name and process id
AGENT_WORKER_SLOTS        turns one worker process runs at once (default 4)
AGENT_PROVIDER_LIMITS     concurrent turns per provider, e.g. "anthropic=3,openai=3"
AGENT_DEFAULT_LIMIT       for providers not listed (default 2)
AGENT_HEARTBEAT_S         heartbeat interval (default 15)
AGENT_STALE_S             heartbeat age after which a turn is lost (default 120)
AGENT_POLL_S              wait when nothing can be claimed (default 1)
AGENT_KEY_CALL_RESERVE_USD  reserve per model call in flight for the key caps (0.02)
AGENT_SYNC_TIMEOUT_S      how long a sync /run waits before answering 202 (default 300)
AGENT_SCALE_WAIT_S        queue wait that suggests another worker (default 30)
AGENT_MCP_URL             the MCP server (default http://ucp-mcp:8000/mcp)
AGENT_MCP_TOKEN           bearer token for ucp-mcp when it runs with one (HARNESS_UCP_TOKEN,
                          its former name, is still read until 0.5.0)
AGENT_CHECKPOINTER_DATABASE_URL  LangGraph's checkpointer (direct endpoint; engine.py)
"""

from __future__ import annotations

import os
import socket
from collections.abc import Mapping
from dataclasses import dataclass, field

from agent_lc.service.db import SCHEMA_DEFAULT, URL_ENV, validate_schema
from agent_lc.service.keycap import DEFAULT_CALL_RESERVE_USD


def parse_limits(text: str) -> dict[str, int]:
    """'anthropic=4, google=2' -> {'anthropic': 4, 'google': 2}."""
    limits: dict[str, int] = {}
    for item in filter(None, (p.strip() for p in text.split(","))):
        name, _, value = item.partition("=")
        limits[name.strip()] = int(value)
    return limits


@dataclass(frozen=True)
class Settings:
    """Backend settings (see module docstring)."""

    database_url: str
    schema: str = SCHEMA_DEFAULT
    worker_id: str = "worker"
    slots: int = 4
    limits: dict[str, int] = field(default_factory=dict)
    default_limit: int = 2
    heartbeat_s: float = 15.0
    stale_s: float = 120.0
    poll_s: float = 1.0
    key_call_reserve_usd: float = DEFAULT_CALL_RESERVE_USD
    sync_timeout_s: float = 300.0
    scale_wait_s: float = 30.0
    mcp_url: str = "http://ucp-mcp:8000/mcp"
    mcp_token: str | None = None

    def __post_init__(self) -> None:
        validate_schema(self.schema)
        if self.slots < 1:
            raise ValueError("AGENT_WORKER_SLOTS must be at least 1")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Read the settings; the database URL is required."""
        env = os.environ if env is None else env
        url = env.get(URL_ENV, "").strip()
        if not url:
            raise ValueError(f"{URL_ENV} is not set (see agent-lc/.env.example)")
        return cls(
            database_url=url,
            schema=env.get("AGENT_SCHEMA", SCHEMA_DEFAULT),
            worker_id=env.get("AGENT_WORKER_ID") or f"{socket.gethostname()}-{os.getpid()}",
            slots=int(env.get("AGENT_WORKER_SLOTS", "4")),
            limits=parse_limits(env.get("AGENT_PROVIDER_LIMITS", "")),
            default_limit=int(env.get("AGENT_DEFAULT_LIMIT", "2")),
            heartbeat_s=float(env.get("AGENT_HEARTBEAT_S", "15")),
            stale_s=float(env.get("AGENT_STALE_S", "120")),
            poll_s=float(env.get("AGENT_POLL_S", "1")),
            key_call_reserve_usd=float(
                env.get("AGENT_KEY_CALL_RESERVE_USD", str(DEFAULT_CALL_RESERVE_USD))
            ),
            sync_timeout_s=float(env.get("AGENT_SYNC_TIMEOUT_S", "300")),
            scale_wait_s=float(env.get("AGENT_SCALE_WAIT_S", "30")),
            mcp_url=env.get("AGENT_MCP_URL", "http://ucp-mcp:8000/mcp"),
            mcp_token=env.get("AGENT_MCP_TOKEN") or env.get("HARNESS_UCP_TOKEN") or None,
        )
