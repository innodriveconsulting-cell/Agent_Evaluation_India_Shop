"""The agent backend, through agent-contract@2 only (no backend code is imported).

``fetch_health`` (no key) serves ``validate``; ``AgentClient`` creates sessions, sends turns
(``POST /run`` async, idempotent on ``request_id``), polls jobs and reads a session's turns
(status and cost per invocation).
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

import httpx

HEALTH_TIMEOUT_S: Final = 30.0
REQUEST_TIMEOUT_S: Final = 60.0
SEND_TRIES: Final = 4  # network errors and 5xx on an idempotent call


class BackendUnavailableError(Exception):
    """The backend did not answer (network error, 5xx after retries, or not JSON)."""


class ContractError(Exception):
    """A 4xx answer: ``{"error": <code>, "detail": <text>}``."""

    def __init__(self, http_status: int, code: str, detail: str) -> None:
        super().__init__(f"{http_status} {code}: {detail}")
        self.http_status = http_status
        self.code = code
        self.detail = detail


def fetch_health(url: str, timeout_s: float = HEALTH_TIMEOUT_S) -> dict[str, Any]:
    """``GET <url>/health`` as a dict (raises ``BackendUnavailableError``)."""
    try:
        response = httpx.get(f"{url}/health", timeout=timeout_s)
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise BackendUnavailableError(f"{url}/health: {exc}") from exc
    if not isinstance(body, dict):
        raise BackendUnavailableError(f"{url}/health did not return a JSON object")
    return body


class AgentClient:
    """One backend, one caller key. Every call is safe to repeat."""

    def __init__(
        self,
        url: str,
        caller_key: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_delay_s: float = 1.0,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=url,
            headers={"Authorization": f"Bearer {caller_key}"},
            timeout=REQUEST_TIMEOUT_S,
            transport=transport,
        )
        self._retry_delay_s = retry_delay_s

    async def aclose(self) -> None:
        """Close the connection pool."""
        await self._http.aclose()

    async def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        delay = self._retry_delay_s
        for attempt in range(1, SEND_TRIES + 1):
            try:
                response = await self._http.request(method, path, json=body)
            except httpx.HTTPError as exc:
                failure = f"{method} {path}: {type(exc).__name__}: {exc}"
            else:
                if response.status_code < 400:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise BackendUnavailableError(f"{method} {path}: not JSON") from exc
                if response.status_code < 500:
                    try:
                        err = response.json()
                    except ValueError:
                        err = {}
                    code = err.get("error", "http_error") if isinstance(err, dict) else ""
                    detail = err.get("detail", response.text) if isinstance(err, dict) else ""
                    raise ContractError(response.status_code, str(code), str(detail))
                failure = f"{method} {path}: HTTP {response.status_code}"
            if attempt < SEND_TRIES:
                await asyncio.sleep(delay)
                delay *= 2
        raise BackendUnavailableError(failure)

    async def create_session(self, app: str, user_id: str, session_id: str) -> dict[str, Any]:
        """Create the session under our id; an existing session of ours is returned as is."""
        try:
            created: dict[str, Any] = await self._call(
                "POST", f"/apps/{app}/users/{user_id}/sessions", {"session_id": session_id}
            )
            return created
        except ContractError as exc:
            if exc.code != "session_exists":
                raise
        return await self.get_session(session_id)  # 404 if it is not ours

    async def send_turn(
        self,
        *,
        app: str,
        user_id: str,
        session_id: str,
        message: str,
        request_id: str,
        run_options: dict[str, Any],
    ) -> dict[str, Any]:
        """``POST /run`` async; a repeated ``request_id`` returns the existing job."""
        body = {
            "app": app,
            "user_id": user_id,
            "session_id": session_id,
            "message": message,
            "mode": "async",
            "request_id": request_id,
            "run_options": run_options,
        }
        out: dict[str, Any] = await self._call("POST", "/run", body)
        return out

    async def get_job(self, job_id: str) -> dict[str, Any]:
        """``GET /jobs/{job_id}``."""
        out: dict[str, Any] = await self._call("GET", f"/jobs/{job_id}")
        return out

    async def get_session(self, session_id: str) -> dict[str, Any]:
        """``GET /sessions/{session_id}`` with its invocations (turns)."""
        out: dict[str, Any] = await self._call("GET", f"/sessions/{session_id}")
        return out

    async def get_events(self, session_id: str, page: int = 500) -> list[dict[str, Any]]:
        """Every event of a session in ``seq`` order (``GET /sessions/{id}/events``, paged)."""
        events: list[dict[str, Any]] = []
        after = -1
        while True:
            out = await self._call(
                "GET", f"/sessions/{session_id}/events?after_seq={after}&limit={page}"
            )
            batch = out.get("events", [])
            events.extend(batch)
            if len(batch) < page:
                return events
            after = int(out["next_after_seq"])
