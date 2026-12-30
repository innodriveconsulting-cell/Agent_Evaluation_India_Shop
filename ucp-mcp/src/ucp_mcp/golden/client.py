"""Minimal MCP client over streamable HTTP, used by the golden check, sample and tests."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import anyio
from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp_types import TextContent

from ..canonical import dumps, sha256_text
from ..constants import AGENT_PROFILE_URL

AGENT_META = {"ucp-agent": {"profile": AGENT_PROFILE_URL}}


@dataclass(frozen=True)
class CallResult:
    """One tool call: structuredContent and its text, or a JSON-RPC error."""

    structured: dict[str, Any] | None
    text: str | None
    error_code: int | None = None
    error_message: str | None = None
    retries: int = 0  # transient -32603 errors retried before this result

    @property
    def sha256(self) -> str:
        """Hash of the canonical structuredContent (or of the error)."""
        if self.structured is not None:
            return sha256_text(dumps(self.structured))
        return sha256_text(f"error:{self.error_code}:{self.error_message}")


INTERNAL_ERROR = -32603
TRANSIENT_ATTEMPTS = 4
TRANSIENT_BACKOFF_S = 5.0


async def call(client: Client, tool: str, arguments: Mapping[str, Any]) -> CallResult:
    """Call a tool and capture the result or the JSON-RPC error.

    An internal server error (-32603, e.g. the database was unreachable) is not a tool
    outcome, so it is retried and counted in ``retries``; content is never retried away.
    """
    for attempt in range(1, TRANSIENT_ATTEMPTS + 1):
        try:
            result = await client.call_tool(tool, dict(arguments))
        except MCPError as exc:
            if exc.code != INTERNAL_ERROR or attempt == TRANSIENT_ATTEMPTS:
                return CallResult(None, None, exc.code, exc.message, attempt - 1)
            await anyio.sleep(TRANSIENT_BACKOFF_S * attempt)
            continue
        text = next((c.text for c in result.content if isinstance(c, TextContent)), None)
        return CallResult(result.structured_content, text, retries=attempt - 1)
    raise AssertionError("unreachable")


async def list_tool_names(url: str) -> list[str]:
    """Names of the tools the server lists."""
    async with Client(url) as client:
        listed = await client.list_tools()
        return sorted(t.name for t in listed.tools)


def run_calls(url: str, calls: Sequence[tuple[str, Mapping[str, Any]]]) -> list[CallResult]:
    """Run calls in order over one connection (synchronous wrapper)."""

    async def main() -> list[CallResult]:
        async with Client(url) as client:
            return [await call(client, tool, args) for tool, args in calls]

    return run_sync(main)


def run_sync[T](fn: Callable[[], Awaitable[T]]) -> T:
    """Run an async function to completion."""
    return anyio.run(fn)


def with_meta(catalog: Mapping[str, Any]) -> dict[str, Any]:
    """Tool arguments with the replay agent's UCP meta."""
    return {"meta": AGENT_META, "catalog": dict(catalog)}
