"""MCP server: official SDK low-level Server over streamable HTTP at /mcp."""

from __future__ import annotations

import hmac
import re
from typing import Any

import anyio
import mcp_types as types
import uvicorn
from mcp.server.lowlevel import Server
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import MCPError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from .. import __version__
from ..constants import CUE_HEADER, SESSION_HEADER, TARGET_HEADER
from ..errors import InvalidParamsError
from ..logging_setup import log_event
from ..mapping.conditions import CueSet
from .runtime import Runtime, execute

SERVER_NAME = "ucp-catalog"
INTERNAL_ERROR_MESSAGE = "The catalog is temporarily unavailable. Try the request again."
_SESSION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_CUE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_TARGET = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def request_headers(ctx: Any) -> Any:
    """HTTP headers of the request behind a handler context, or None (stdio, in-process).

    The low-level server hands handlers a context whose ``request`` is the HTTP request;
    other context types carry them as ``transport.headers``.
    """
    headers = getattr(getattr(ctx, "request", None), "headers", None)
    if headers is None:
        headers = getattr(getattr(ctx, "transport", None), "headers", None)
    return headers


def header_value(headers: Any, name: str, pattern: re.Pattern[str]) -> str | None:
    """A header's value if present and well formed, else None."""
    if not headers:
        return None
    items = headers.items() if hasattr(headers, "items") else []
    value = next((v for k, v in items if k.lower() == name.lower()), None)
    return value if isinstance(value, str) and pattern.match(value) else None


def session_id_from(headers: Any) -> str | None:
    """The X-Session-Id header value if present and well formed, else None."""
    return header_value(headers, SESSION_HEADER, _SESSION_ID)


def condition_from(headers: Any) -> tuple[str | None, str | None]:
    """The (cue, target) the harness chose for this session, from its two headers."""
    return header_value(headers, CUE_HEADER, _CUE), header_value(headers, TARGET_HEADER, _TARGET)


def build_server(runtime: Runtime) -> Server[Any]:
    """Low-level MCP server with exactly the three UCP catalog tools."""
    tools = [
        types.Tool(name=d.name, description=d.description, input_schema=d.input_schema)
        for d in sorted(runtime.definitions.values(), key=lambda d: d.name)
    ]

    async def list_tools(
        ctx: Any, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        name, arguments = params.name, dict(params.arguments or {})
        if name not in runtime.definitions:
            raise MCPError(code=types.INVALID_PARAMS, message=f"Unknown tool: {name}")
        headers = request_headers(ctx)
        session_id = session_id_from(headers)
        cue, target = condition_from(headers)
        try:
            result, text = await anyio.to_thread.run_sync(
                execute, runtime, name, arguments, session_id, cue, target
            )
        except InvalidParamsError as exc:
            raise MCPError(code=types.INVALID_PARAMS, message=exc.message, data=exc.data) from None
        except Exception as exc:
            # The redacted detail goes to the log only. The client (and so the model's
            # transcript) gets a fixed message: never a driver error, host or role name.
            log_event("tool_error", tool=name, error=runtime.db.redact(repr(exc)))
            raise MCPError(code=types.INTERNAL_ERROR, message=INTERNAL_ERROR_MESSAGE) from None
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)], structured_content=result
        )

    return Server(
        SERVER_NAME,
        version=__version__,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def build_app(runtime: Runtime) -> Starlette:
    """ASGI app: /mcp (stateless streamable HTTP, JSON responses) and /healthz."""
    hosts = list(runtime.settings.allowed_hosts)
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=[f"http://{h}" for h in hosts],
    )

    cues = runtime.context.cues or CueSet.empty()

    async def healthz(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "catalog_version": runtime.context.catalog_version,
                "cue_set": cues.version,
                "cue_set_hash": cues.hash,
                "index_hash": runtime.context.index_hash,
                "status": "ok",
            }
        )

    app = build_server(runtime).streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=security,
        host=runtime.settings.host,
        custom_starlette_routes=[Route("/healthz", healthz, methods=["GET"])],
    )
    if runtime.settings.token:
        app.add_middleware(BearerTokenMiddleware, token=runtime.settings.token)
    return app


class BearerTokenMiddleware:
    """Require ``Authorization: Bearer <token>`` on every path except ``/healthz``.

    Set through ``UCP_MCP_TOKEN``. It is meant for the public tunnel: without it anyone with
    the URL could query the catalog and write fake session ids into the exposure log.
    """

    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass the request through when the token matches; answer 401 otherwise."""
        if scope["type"] != "http" or scope.get("path") == "/healthz":
            await self._app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        given = headers.get(b"authorization", b"")
        if not hmac.compare_digest(given, self._expected):
            log_event("unauthorized", path=scope.get("path"))
            response = JSONResponse({"error": "unauthorized"}, status_code=401)
            await response(scope, receive, send)
            return
        await self._app(scope, receive, send)


def serve(runtime: Runtime) -> None:
    """Run the HTTP server until interrupted."""
    settings = runtime.settings
    log_event(
        "listening",
        host=settings.host,
        port=settings.port,
        path="/mcp",
        token=bool(settings.token),
    )
    # log_config=None: uvicorn's records propagate to the root logger, whose handler redacts.
    uvicorn.run(
        build_app(runtime),
        host=settings.host,
        port=settings.port,
        log_level="warning",
        log_config=None,
        access_log=False,
    )
