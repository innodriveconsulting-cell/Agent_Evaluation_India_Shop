"""JSON-lines logging to stderr, with secret redaction on every record.

Log lines are never part of a tool response. Every record that reaches stderr, from this
package or from any library (MCP SDK, uvicorn, psycopg), passes through ``RedactingFormatter``,
so a connection string or password can never be printed, even inside a library traceback.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

LOGGER_NAME = "ucp_mcp"
URL_PLACEHOLDER = "<DATABASE_URL>"
PASSWORD_PLACEHOLDER = "<password>"

# Any Postgres URL with a userinfo password, wherever it appears (library messages included).
_URL_PASSWORD = re.compile(r"(postgres(?:ql)?://[^:/@\s]+:)[^@\s]+@")
# Keyword/value connection strings (password=secret, password='se cret') and URL query
# parameters (?password=secret&...).
_KEYWORD_PASSWORD = re.compile(r"(?i)(\bpassword\s*=\s*)(?:'[^']*'|[^\s&'\"]+)")

_SECRET = ""


def configure(level: str = "INFO") -> None:
    """Send every log record to stderr as one JSON object per line, redacted.

    ``ucp_mcp`` records are already JSON (see ``log_event``) and are written as they are.
    Records from other loggers are wrapped as ``{"event": "log", "logger": ..., ...}`` so the
    output stays one JSON object per line.
    """
    root = logging.getLogger()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(RedactingFormatter())
    root.handlers[:] = [handler]
    root.setLevel(logging.WARNING)
    logger = logging.getLogger(LOGGER_NAME)
    logger.handlers[:] = []
    logger.setLevel(level)
    logger.propagate = True


def set_secret(secret: str) -> None:
    """Register the connection string so every later log record redacts it."""
    global _SECRET
    _SECRET = secret or ""


def log_event(event: str, **fields: Any) -> None:
    """Write one JSON line: ``{"event": ..., "ts": ..., **fields}``."""
    record = {"event": event, "ts": round(time.time(), 3), **fields}
    logging.getLogger(LOGGER_NAME).info(json.dumps(record, sort_keys=True, default=str))


class RedactingFormatter(logging.Formatter):
    """Formats a record as one JSON line and redacts the registered secret from it."""

    def format(self, record: logging.LogRecord) -> str:
        """Render the record (with any traceback) and redact it."""
        message = record.getMessage()
        if record.name != LOGGER_NAME or not message.startswith("{"):
            payload: dict[str, Any] = {
                "event": "log",
                "level": record.levelname,
                "logger": record.name,
                "message": message,
                "ts": round(record.created, 3),
            }
            if record.exc_info:
                payload["exception"] = self.formatException(record.exc_info)
            message = json.dumps(payload, sort_keys=True, default=str)
        elif record.exc_info:
            message = message + " " + json.dumps(self.formatException(record.exc_info))
        return redact(message, _SECRET)


def _passwords(secret: str) -> list[str]:
    """Every form of the password hidden in a connection string (URL or keyword/value)."""
    found: list[str] = []
    if "://" in secret:
        parts = urlsplit(secret)
        if parts.password:
            found += [parts.password, unquote(parts.password)]
        for value in parse_qs(parts.query).get("password", []):
            found.append(value)
    for match in _KEYWORD_PASSWORD.finditer(secret):
        value = match.group(0)[len(match.group(1)) :]
        found.append(value.strip("'"))
    return [p for p in dict.fromkeys(found) if p]


def redact(text: str, secret: str = "") -> str:
    """Remove a connection string and its password from text before it is logged or raised.

    The whole secret is replaced first, then every spelling of its password (raw, percent
    encoded, decoded). Finally any Postgres URL password or ``password=`` value that appears
    in the text itself is masked, whatever the source of the text.
    """
    out = text
    if secret:
        out = out.replace(secret, URL_PLACEHOLDER)
        for password in sorted(_passwords(secret), key=len, reverse=True):
            out = out.replace(password, PASSWORD_PLACEHOLDER)
    out = _URL_PASSWORD.sub(rf"\g<1>{PASSWORD_PLACEHOLDER}@", out)
    return _KEYWORD_PASSWORD.sub(rf"\g<1>{PASSWORD_PLACEHOLDER}", out)
