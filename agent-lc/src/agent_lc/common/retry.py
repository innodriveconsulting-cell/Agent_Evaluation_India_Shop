# First copied on 2026-11-02 from harness/src/harness/retry.py (commit 68cdd32); reduced on
# 2026-11-04 to failure classification (the retries themselves are the SDKs' own).
"""Which failures are infrastructure failures (provider-neutral).

HTTP 429, 5xx, timeouts and connection errors are infrastructure failures: the turn ends as
``infra_error`` and the caller may try again in a new session. Everything else (a 400, a
refusal, malformed output) is final.
"""

from __future__ import annotations

from typing import Final

_TIMEOUT_NAMES: Final = ("timeout", "timedout", "deadline")
# Error classes that mean an infrastructure failure.
INFRASTRUCTURE_CLASSES: Final = frozenset({"rate_limit", "server_error", "timeout", "network"})
_CONNECTION_NAMES: Final = ("connect", "network", "remoteprotocol", "readerror")


def status_code(exc: BaseException) -> int | None:
    """HTTP status of an SDK error, if it has one (``status_code``, ``code`` or ``status``)."""
    for attr in ("status_code", "code", "status"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and 100 <= value <= 599:
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def infrastructure_class(exc: BaseException) -> str | None:
    """Error class if ``exc`` is an infrastructure failure, else None.

    429 -> ``rate_limit``, 5xx (and 529 overload) -> ``server_error``, timeouts ->
    ``timeout``, connection problems -> ``network``.
    """
    status = status_code(exc)
    if status == 429:
        return "rate_limit"
    if status is not None and status >= 500:
        return "server_error"
    names = " ".join(c.__name__.lower() for c in type(exc).__mro__)
    if any(n in names for n in _TIMEOUT_NAMES) or isinstance(exc, TimeoutError):
        return "timeout"
    if status is None and (
        any(n in names for n in _CONNECTION_NAMES) or isinstance(exc, ConnectionError)
    ):
        return "network"
    return None
