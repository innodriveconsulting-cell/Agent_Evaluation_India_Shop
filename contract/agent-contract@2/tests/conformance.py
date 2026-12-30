"""Conformance checks of agent-contract@2 against a running backend (any implementation).

Each check takes a base URL, a caller key and an app the backend serves, calls the API like
any client and checks the answers and the recorded trajectory. It uses only ``httpx`` and the
committed ``events.schema.json``, never backend code. First copied from the @1 suite
(contract/tests/conformance.py) on 2026-11-02; @2 adds the trajectory checks: every model
call names its raw request and response, every tool call has exactly one result after it.
"""

import json
import time
import uuid
from pathlib import Path

import httpx

CONTRACT = "agent-contract@2"
SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "events.schema.json").read_text())
EVENT_TYPES = set(SCHEMA["payloads"])
ENVELOPE = set(SCHEMA["envelope"]["required"])
STATUSES = {
    "completed",
    "output_limit",
    "step_limit",
    "context_overflow",
    "budget_blocked",
    "infra_error",
    "error",
}


def client(base, key):
    return httpx.Client(base_url=base, headers={"Authorization": f"Bearer {key}"}, timeout=330)


def check_health(base):
    body = httpx.get(f"{base}/health", timeout=30).json()
    assert body["contract_version"] == CONTRACT, body
    assert body["profiles"], "a backend serves at least one app"
    assert {"queued", "running"} <= set(body["queue"])


def check_auth(base):
    r = httpx.post(f"{base}/run", json={"app": "x", "user_id": "u", "message": "hi"}, timeout=30)
    assert r.status_code == 401 and r.json()["error"] == "unauthorized"


def check_trajectory(events):
    """Model calls name both raw bodies; each tool call has exactly one result after it."""
    open_calls = {}
    for e in events:
        if e["type"] == "model_call":
            assert e["payload"]["raw_request_ref"] and e["payload"]["raw_response_ref"], e
        elif e["type"] == "tool_call":
            open_calls[e["payload"]["call_id"]] = e["seq"]
        elif e["type"] == "tool_result":
            assert open_calls.pop(e["payload"]["call_id"], None) is not None, e
            assert e["raw_ref"], e
    assert not open_calls, f"tool calls without a result: {open_calls}"


def check_events(events, first_type="user_message"):
    assert events, "a turn has events"
    for e in events:
        assert set(e) >= ENVELOPE, e
        assert e["type"] in EVENT_TYPES, e["type"]
        assert e["event_id"] == f"{e['session_id']}:{e['seq']:06d}"
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert events[0]["type"] == first_type and events[-1]["type"] == "invocation_end"
    assert events[-1]["payload"]["status"] in STATUSES
    check_trajectory(events)


def check_turn_and_resume(base, key, app):
    user = f"conformance-{uuid.uuid4().hex[:8]}"
    with client(base, key) as c:
        r = c.post("/run", json={"app": app, "user_id": user, "message": "a men's t-shirt"})
        assert r.status_code == 200, r.text
        first = r.json()
        assert first["result"]["status"] in STATUSES
        check_events(first["events"])
        sid = first["session_id"]
        r = c.post(
            "/run",
            json={"app": app, "user_id": user, "session_id": sid, "message": "something cheaper?"},
        )
        assert r.json()["job"]["turn_no"] == 2
        events = c.get(f"/sessions/{sid}/events", params={"limit": 5000}).json()["events"]
        assert events[0]["type"] == "session_created" and events[0]["seq"] == 0
        assert [e["seq"] for e in events] == list(range(len(events)))
        check_trajectory(events)
        session = c.get(f"/sessions/{sid}").json()
        assert [i["turn_no"] for i in session["invocations"]] == [1, 2]
        assert session["manifest"]["contract_version"] == CONTRACT


def check_idempotency_and_async(base, key, app):
    user = f"conformance-{uuid.uuid4().hex[:8]}"
    request_id = f"req-{uuid.uuid4().hex[:8]}"
    body = {
        "app": app,
        "user_id": user,
        "message": "a shirt",
        "mode": "async",
        "request_id": request_id,
    }
    with client(base, key) as c:
        a = c.post("/run", json=body).json()
        b = c.post("/run", json=body).json()
        assert a["job"]["job_id"] == b["job"]["job_id"]
        job_id = a["job"]["job_id"]
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            job = c.get(f"/jobs/{job_id}").json()
            if job["state"] in ("done", "failed"):
                break
            time.sleep(0.2)
        assert job["state"] in ("done", "failed") and job["status"] in STATUSES


def check_all(base, key, app):
    check_health(base)
    check_auth(base)
    check_turn_and_resume(base, key, app)
    check_idempotency_and_async(base, key, app)
