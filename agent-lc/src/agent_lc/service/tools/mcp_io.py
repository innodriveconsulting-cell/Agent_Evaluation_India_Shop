# First copied on 2026-11-02 from harness/src/harness/plugins/environments/ucp_shopping/
# mcp_io.py (commit 68cdd32); reduced on 2026-11-04 to the client this backend uses.
"""Thin MCP client: connect with the session header, list tools, call them, read results.

Only the session header (and a nonce) is ever sent with a call; the agent's tool server
receives nothing else from this backend.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any, Final

import httpx2
import mcp_types as types
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from agent_lc.common.canonical import dumps

SESSION_HEADER: Final = "X-Session-Id"
# Random per opening of a session. Server-side state is keyed by session id and nonce, so
# running the same session id again (a manual re-run) never sees an earlier run's state.
NONCE_HEADER: Final = "X-Session-Nonce"
TIMEOUT_S: Final = 60.0
# Whole tool call, above the HTTP timeout, so a hung call ends this session only.
CALL_TIMEOUT_S: Final = 90.0


@dataclass(frozen=True)
class ToolCallResult:
    """One MCP tool call as the client saw it.

    ``raw`` is the exact text content returned (or the JSON-RPC error rendered as JSON); it
    is stored before ``structured`` is used.
    """

    raw: str
    structured: dict[str, Any] | None
    is_error: bool
    error_code: int | None = None


class McpConnection:
    """One MCP client connection to one server, carrying the session header."""

    def __init__(
        self,
        url: str,
        session_id: str | None = None,
        nonce: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._url = url
        self._headers = {SESSION_HEADER: session_id} if session_id else {}
        if nonce:
            self._headers[NONCE_HEADER] = nonce
        self._headers.update(headers or {})
        self._stack = AsyncExitStack()
        self._client: Client | None = None

    async def __aenter__(self) -> McpConnection:
        http = httpx2.AsyncClient(headers=self._headers, timeout=TIMEOUT_S)
        await self._stack.enter_async_context(http)
        transport = streamable_http_client(self._url, http_client=http)
        self._client = await self._stack.enter_async_context(Client(transport))
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._stack.aclose()
        self._client = None

    @property
    def client(self) -> Client:
        """The open client."""
        if self._client is None:
            raise RuntimeError("connection is not open")
        return self._client

    async def list_tools(self) -> list[types.Tool]:
        """All tools the server lists."""
        return list((await self.client.list_tools()).tools)

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolCallResult:
        """Call a tool. JSON-RPC errors become error results, never exceptions.

        The call runs in its own task with a time limit. A call that hangs, or that the
        MCP client cancels internally, raises TimeoutError (an infrastructure failure for
        this session only) instead of a CancelledError that would stop the whole worker.
        """
        inner = asyncio.ensure_future(self.client.call_tool(name, dict(arguments)))
        try:
            result = await asyncio.wait_for(inner, CALL_TIMEOUT_S)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise  # the caller itself is being cancelled
            raise TimeoutError(f"{name}: the MCP call was cancelled") from None
        except MCPError as exc:
            raw = dumps({"error": {"code": exc.code, "message": exc.message}})
            return ToolCallResult(raw, None, True, exc.code)
        text = next((c.text for c in result.content if isinstance(c, types.TextContent)), "")
        structured = result.structured_content
        return ToolCallResult(text, dict(structured) if structured else None, result.is_error)
