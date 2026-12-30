# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/tools/mcp.py
"""MCP tools exactly as the server serves them (design 3.6, decisions O4 and Q-META).

- Tool names and descriptions are offered unchanged. UCP ``meta`` (the platform's identity,
  which UCP maps to an HTTP header) is filled by the harness, not by the model (decision
  2026-11-12, IndiaShop study): ``meta`` is removed from the input schemas the model sees and
  ``HARNESS_META`` is set on every call before it reaches the server, replacing any ``meta``
  the model sent. The tool_call event keeps the model's arguments as it sent them. Results go
  to the model unchanged (the text content).
- Every connection carries ``X-Session-Id: <session_id>`` so the server's tool log joins to
  the agent's events. No condition headers are ever sent.
- The raw response is stored before anything else uses it.
- A JSON-RPC -32602 answer (the server refused the arguments) is an error result with
  ``reject_reason`` ``invalid_arguments``; the model sees the server's error text.
- Connection failures and timeouts raise: the engine ends the turn as ``infra_error``.
"""

from __future__ import annotations

import copy
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any, Final

import httpx2

from agent_lc.common.canonical import sha256_json
from agent_lc.common.schemas.events import RawPayload
from agent_lc.common.schemas.messages import ToolCallPart, ToolDefinition, ToolResultPart
from agent_lc.service.events import RejectReason
from agent_lc.service.tools.base import RawStore, ToolOutcome
from agent_lc.service.tools.mcp_io import McpConnection

INVALID_PARAMS: Final = -32602
HEALTH_TIMEOUT_S: Final = 10.0
META_KEY: Final = "meta"
# The platform identity sent with every call (UCP meta, ucp-agent profile). ``.invalid`` is a
# reserved top-level domain: the URL names the harness and resolves nowhere.
HARNESS_META: Final[dict[str, Any]] = {
    "ucp-agent": {"profile": "https://agent-lc.invalid/ucp-profile"}
}


def offered_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """The input schema the model sees: the served schema without ``meta``."""
    out = copy.deepcopy(dict(schema))
    props = out.get("properties")
    if isinstance(props, dict):
        props.pop(META_KEY, None)
    required = out.get("required")
    if isinstance(required, list):
        kept = [r for r in required if r != META_KEY]
        if kept:
            out["required"] = kept
        else:
            out.pop("required")
    return out


def with_meta(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments sent to the server: the model's, with the harness's ``meta``."""
    sent = dict(arguments)
    sent[META_KEY] = copy.deepcopy(HARNESS_META)
    return sent


def tools_sha256(tools: tuple[ToolDefinition, ...]) -> str:
    """sha256 of the canonical tool list (names, descriptions, schemas), as offered."""
    return sha256_json([t.model_dump(mode="json") for t in tools])


class McpToolSession:
    """The tools of one MCP server for one session."""

    def __init__(self, conn: McpConnection, tools: tuple[ToolDefinition, ...]) -> None:
        self._conn = conn
        self._tools = tools

    @property
    def definitions(self) -> tuple[ToolDefinition, ...]:
        """The tools as offered to the model (served schemas without ``meta``)."""
        return self._tools

    async def call(self, call: ToolCallPart, store_raw: RawStore) -> ToolOutcome:
        """Call the tool with the model's arguments plus the harness's ``meta``."""
        response = await self._conn.call(call.tool_name, with_meta(call.arguments))
        raw = RawPayload(source=call.tool_name, content_type="application/json", body=response.raw)
        ref = await store_raw(raw)
        result = ToolResultPart(
            call_id=call.call_id, content=response.raw, is_error=response.is_error
        )
        reject: RejectReason | None = None
        if response.error_code == INVALID_PARAMS:
            reject = "invalid_arguments"
        return ToolOutcome(result=result, raw_ref=ref, reject_reason=reject)


class McpToolProvider:
    """Opens MCP sessions to one server and reads its health."""

    def __init__(self, url: str, token: str | None = None) -> None:
        self.url = url
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}

    @asynccontextmanager
    async def session(self, session_id: str) -> AsyncIterator[McpToolSession]:
        """An open connection for one session, with the tools it lists."""
        async with McpConnection(self.url, session_id, headers=self._headers) as conn:
            listed = await conn.list_tools()
            tools = tuple(
                ToolDefinition(
                    name=t.name,
                    description=t.description or "",
                    input_schema=offered_schema(t.input_schema),
                )
                for t in listed
            )
            yield McpToolSession(conn, tools)

    @property
    def health_url(self) -> str:
        """``/healthz`` next to the MCP endpoint."""
        return self.url.rsplit("/mcp", 1)[0] + "/healthz"

    async def health(self) -> Mapping[str, Any]:
        """The server's health JSON (raises when it is unreachable or not 200)."""
        async with httpx2.AsyncClient(timeout=HEALTH_TIMEOUT_S, headers=self._headers) as http:
            response = await http.get(self.health_url)
            response.raise_for_status()
            data = response.json()
        return data if isinstance(data, dict) else {}

    async def environment(self, probe_session: str = "agent-health") -> dict[str, Any]:
        """Health plus the tool list hash: the environment part of a version manifest."""
        started = time.monotonic()
        health = dict(await self.health())
        async with self.session(probe_session) as tools:
            digest = tools_sha256(tools.definitions)
            names = [t.name for t in tools.definitions]
        return {
            "mcp_endpoint": self.url.split("://", 1)[-1].split("/", 1)[0],
            "catalog_version": health.get("catalog_version"),
            "index_hash": health.get("index_hash"),
            "mcp_tools_sha256": digest,
            "mcp_tools": names,
            "health_ms": round((time.monotonic() - started) * 1000, 1),
        }
