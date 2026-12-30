"""A fake agent-contract@2 backend for runner tests (httpx MockTransport, in process).

It keeps sessions, jobs and invocations like the real API: sessions under the caller's id
(409 ``session_exists`` on a repeat), ``POST /run`` async and idempotent on ``request_id``, a
job that finishes after ``polls_to_finish`` polls, and ``GET /sessions/{id}`` with each turn's
status and cost. ``script(app, session_id, turn_no)`` decides how each turn ends: a turn status
(``completed``, ``infra_error``, ...) or ``("http", code, error)`` to refuse the ``/run``.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

Script = Callable[[str, str, int], Any]

HEALTH: dict[str, Any] = {
    "status": "ok",
    "backend": "langchain",
    "backend_version": "agent-lc 0.3.0",
    "contract_version": "agent-contract@2",
    "mcp": {
        "catalog_version": "cv-e414031f1dda",
        "index_hash": "326b8066",
        "mcp_tools_sha256": "ec26d32a",
    },
    "profiles": [
        {"app": "haiku", "version": "0.2.0", "hash": "prof-h2"},
        {"app": "gpt-5-4", "version": "0.1.0", "hash": "prof-g1"},
    ],
    "queue": {},
}


@dataclass
class FakeBackend:
    script: Script = lambda app, session_id, turn_no: "completed"  # noqa: E731
    cost_usd: float = 0.01
    polls_to_finish: int = 1
    health: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(HEALTH))
    sessions: dict[str, dict[str, Any]] = field(default_factory=dict)
    jobs: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_request: dict[str, str] = field(default_factory=dict)
    log: list[tuple[str, str]] = field(default_factory=list)  # (method path, detail)
    # Applied to a session's events before they are served (to test the audit).
    corrupt: Callable[[str, list[dict[str, Any]]], list[dict[str, Any]]] | None = None

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def fetch(self, url: str) -> dict[str, Any]:
        return copy.deepcopy(self.health)

    def messages(self, session_id: str) -> list[str]:
        return [i["message"] for i in self.sessions[session_id]["invocations"]]

    def runs_sent(self) -> int:
        return sum(1 for m, _ in self.log if m == "POST /run")

    def _json(self, status: int, body: Any) -> httpx.Response:
        return httpx.Response(status, json=body)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        self.log.append((f"{request.method} {re.sub(r'/[^/]+$', '', path) or path}", path))
        m = re.fullmatch(r"/apps/([^/]+)/users/([^/]+)/sessions", path)
        if request.method == "POST" and m:
            self.log[-1] = ("POST sessions", body["session_id"])
            sid = body["session_id"]
            if sid in self.sessions:
                return self._json(409, {"error": "session_exists", "detail": "exists"})
            self.sessions[sid] = {
                "session_id": sid,
                "app": m.group(1),
                "user_id": m.group(2),
                "invocations": [],
            }
            return self._json(201, self._session_out(sid))
        if request.method == "POST" and path == "/run":
            self.log[-1] = ("POST /run", body["request_id"])
            if body["request_id"] in self.by_request:
                job = self.jobs[self.by_request[body["request_id"]]]
                return self._json(202, self._run_out(job))
            sid = body["session_id"]
            if sid not in self.sessions:
                return self._json(404, {"error": "not_found", "detail": "no such session"})
            turn_no = len(self.sessions[sid]["invocations"]) + 1
            outcome = self.script(body["app"], sid, turn_no)
            if isinstance(outcome, tuple):
                _, code, error = outcome
                return self._json(code, {"error": error, "detail": f"refused: {error}"})
            job_id = f"job-{len(self.jobs) + 1:04d}"
            inv = {
                "invocation_id": f"inv-{len(self.jobs) + 1:04d}",
                "turn_no": turn_no,
                "message": body["message"],
                "status": None,
                "final": outcome,
            }
            self.sessions[sid]["invocations"].append(inv)
            job = {
                "job_id": job_id,
                "session_id": sid,
                "invocation_id": inv["invocation_id"],
                "turn_no": turn_no,
                "state": "queued",
                "status": None,
                "polls": 0,
            }
            self.jobs[job_id] = job
            self.by_request[body["request_id"]] = job_id
            return self._json(202, self._run_out(job))
        m = re.fullmatch(r"/jobs/([^/]+)", path)
        if request.method == "GET" and m:
            job = self.jobs[m.group(1)]
            job["polls"] += 1
            if job["state"] != "done" and job["polls"] >= self.polls_to_finish:
                inv = self._inv(job)
                inv["status"] = inv["final"]
                job["status"] = inv["final"]
                job["state"] = "failed" if inv["final"] in ("infra_error", "error") else "done"
            return self._json(200, self._job_out(job))
        m = re.fullmatch(r"/sessions/([^/]+)/events", path)
        if request.method == "GET" and m:
            sid = m.group(1)
            if sid not in self.sessions:
                return self._json(404, {"error": "not_found", "detail": "no such session"})
            events = self.events(sid)
            after = int(request.url.params.get("after_seq", -1))
            limit = int(request.url.params.get("limit", 500))
            page = [e for e in events if e["seq"] > after][:limit]
            nxt = page[-1]["seq"] if page else after
            return self._json(200, {"events": page, "next_after_seq": nxt})
        m = re.fullmatch(r"/sessions/([^/]+)", path)
        if request.method == "GET" and m:
            if m.group(1) not in self.sessions:
                return self._json(404, {"error": "not_found", "detail": "no such session"})
            return self._json(200, self._session_out(m.group(1)))
        return self._json(404, {"error": "not_found", "detail": path})

    def events(self, sid: str) -> list[dict[str, Any]]:
        """A session's trajectory as the real backend records it (finished turns only)."""
        out: list[dict[str, Any]] = []

        def add(etype: str, inv: str | None, payload: dict[str, Any], raw: str | None = None):
            out.append(
                {
                    "session_id": sid,
                    "seq": len(out),
                    "event_id": f"{sid}:{len(out):06d}",
                    "invocation_id": inv,
                    "turn_no": 0,
                    "step_no": 0,
                    "author": "agent",
                    "type": etype,
                    "ts": "2026-11-03T00:00:00Z",
                    "payload": payload,
                    "raw_ref": raw,
                }
            )

        add("session_created", None, {})
        for i in self.sessions[sid]["invocations"]:
            if i["status"] is None:
                continue
            inv = i["invocation_id"]
            text = {"actor": "user", "parts": [{"type": "text", "text": i["message"]}]}
            add("user_message", inv, {"message": text})
            add("model_call", inv, {"raw_request_ref": f"r-{inv}-1q", "raw_response_ref": "r1"})
            add("tool_call", inv, {"call_id": f"c-{inv}", "tool": "search_catalog"})
            add("tool_result", inv, {"call_id": f"c-{inv}", "is_error": False}, f"t-{inv}")
            add("model_call", inv, {"raw_request_ref": f"r-{inv}-2q", "raw_response_ref": "r2"})
            add("agent_message", inv, {"text": "Here is one."})
            add("invocation_end", inv, {"status": i["status"], "cost_usd": self.cost_usd})
        return self.corrupt(sid, out) if self.corrupt else out

    def _inv(self, job: dict[str, Any]) -> dict[str, Any]:
        invs = self.sessions[job["session_id"]]["invocations"]
        return next(i for i in invs if i["invocation_id"] == job["invocation_id"])

    def _job_out(self, job: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in job.items() if k != "polls"}
        out.update(retryable=job["status"] == "infra_error", queued_behind=None)
        return out

    def _run_out(self, job: dict[str, Any]) -> dict[str, Any]:
        return {
            "session_id": job["session_id"],
            "invocation_id": job["invocation_id"],
            "job": self._job_out(job),
        }

    def _session_out(self, sid: str) -> dict[str, Any]:
        s = self.sessions[sid]
        return {
            "session_id": sid,
            "app": s["app"],
            "user_id": s["user_id"],
            "profile_hash": "prof-x",
            "manifest": {},
            "state": {},
            "turns": len(s["invocations"]),
            "invocations": [
                {
                    "invocation_id": i["invocation_id"],
                    "turn_no": i["turn_no"],
                    "status": i["status"],
                    "status_reason": None,
                    "steps": 2 if i["status"] else 0,
                    "tool_calls": 1 if i["status"] else 0,
                    "cost_usd": self.cost_usd if i["status"] else None,
                }
                for i in s["invocations"]
            ],
        }
