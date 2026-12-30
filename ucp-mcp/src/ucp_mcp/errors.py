"""Exceptions with a fixed meaning for the server."""

from __future__ import annotations

from typing import Any


class InvalidParamsError(Exception):
    """Tool arguments are invalid. Returned to the client as JSON-RPC -32602."""

    def __init__(self, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.data = data


class StartupCheckError(Exception):
    """A startup check failed; the server must not serve."""
