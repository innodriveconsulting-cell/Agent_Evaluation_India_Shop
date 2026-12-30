"""UCP response envelope and messages."""

from __future__ import annotations

from typing import Any

from ..constants import UCP_VERSION


def ucp(capability: str, *, error: bool = False) -> dict[str, Any]:
    """The ``ucp`` metadata object; ``status`` appears only on errors."""
    meta: dict[str, Any] = {
        "version": UCP_VERSION,
        "capabilities": {capability: [{"version": UCP_VERSION}]},
    }
    if error:
        meta["status"] = "error"
    return meta


def info(code: str, content: str) -> dict[str, Any]:
    """Info message."""
    return {"type": "info", "code": code, "content": content}


def warning(code: str, content: str) -> dict[str, Any]:
    """Warning message (platforms must display it)."""
    return {"type": "warning", "code": code, "content": content}


def error(code: str, content: str, severity: str) -> dict[str, Any]:
    """Error message; severity is required by UCP."""
    return {"type": "error", "code": code, "content": content, "severity": severity}


def error_response(capability: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """UCP error response (``ucp.status`` = "error")."""
    return {"ucp": ucp(capability, error=True), "messages": messages}
