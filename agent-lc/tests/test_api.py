"""The API end to end: real ucp-mcp, LangGraph engine, a scripted Responses endpoint.

First copied from agent/tests/test_api.py (2026-11-02); the fake model and fake MCP server
are replaced by the gpt-5-4 profile pointed at a scripted endpoint and the real ucp-mcp.
"""

import asyncio
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from agent_lc import BACKEND, BACKEND_VERSION
from agent_lc.__main__ import setup_checkpointer
from agent_lc.engine import LangGraphEngine
from agent_lc.service.api import create_app
from agent_lc.service.config import Settings
from agent_lc.service.migrate import migrate
from agent_lc.service.profiles import ProfileSet
from agent_lc.service.runtime import Runtime
from agent_lc.service.store import create_caller
from conftest import MCP_URL, needs_mcp
from fakes import real_profile, responses_server
from servers import serving

SCHEMA = "agent_lc_v1"
pytestmark = needs_mcp


async def _prepare(url):
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await migrate(conn, schema=SCHEMA)
        await conn.execute(
            "INSERT INTO agent_lc_v1.api_keys (key_label, provider, cap_usd, stop_usd, "
            "counts_from) VALUES ('OPENAI_API_KEY', 'openai', 10, 9, now())"
        )
        keys = (
            await create_caller(conn, schema=SCHEMA, caller_id="alice"),
            await create_caller(conn, schema=SCHEMA, caller_id="bob"),
        )
    await setup_checkpointer(url, SCHEMA)
    return keys


@pytest.fixture
def api(empty_db, monkeypatch):
    alice, bob = asyncio.run(_prepare(empty_db))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("AGENT_DATABASE_URL", empty_db)
    server = responses_server()
    with serving(server) as base:
        profiles = ProfileSet([real_profile("gpt-5-4", base), real_profile("haiku", base)])
        settings = Settings(database_url=empty_db, mcp_url=MCP_URL, poll_s=0.05, sync_timeout_s=60)
        runtime = Runtime.load(
            settings,
            profiles=profiles,
            backend=BACKEND,
            backend_version=BACKEND_VERSION,
            engine_class=LangGraphEngine,
        )
        with TestClient(create_app(runtime, worker_slots=2)) as client:
            client.alice = {"Authorization": f"Bearer {alice}"}
            client.bob = {"Authorization": f"Bearer {bob}"}
            client.server = server
            yield client


def run(client, message="white shirt under 800", headers=None, **body):
    payload = {"app": "gpt-5-4", "user_id": "u1", "message": message, **body}
    return client.post("/run", json=payload, headers=client.alice if headers is None else headers)


def test_a_key_is_required(api):
    assert run(api, headers={}).status_code == 401
    assert run(api, headers={"Authorization": "Bearer nope"}).json()["error"] == "unauthorized"


def test_health_reports_versions_profiles_and_queue(api):
    body = api.get("/health").json()
    assert body["status"] == "ok" and body["contract_version"] == "agent-contract@2"
    assert body["backend"] == "langchain"
    assert body["mcp"]["catalog_version"] == "cv-e414031f1dda"
    assert {"gpt-5-4", "haiku"} <= {p["app"] for p in body["profiles"]}
    assert body["queue"]["queued"] == 0


def test_sync_run_then_resume(api):
    first = run(api)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["result"]["status"] == "completed"
    assert body["result"]["reply"] == "I recommend P1."
    types = [e["type"] for e in body["events"]]
    assert types[0] == "user_message" and types[-1] == "invocation_end"
    assert "tool_result" in types
    sid = body["session_id"]
    second = run(api, "can you focus on Men's", session_id=sid)
    assert second.json()["job"]["turn_no"] == 2
    session = api.get(f"/sessions/{sid}", headers=api.alice).json()
    assert [i["status"] for i in session["invocations"]] == ["completed", "completed"]
    assert session["manifest"]["mcp_tools"] == ["get_product", "lookup_catalog", "search_catalog"]
    assert session["manifest"]["catalog_version"] == "cv-e414031f1dda"
    assert session["manifest"]["backend"] == "langchain"
    page = api.get(f"/sessions/{sid}/events?limit=3", headers=api.alice).json()
    assert [e["seq"] for e in page["events"]] == [0, 1, 2]
    rest = api.get(
        f"/sessions/{sid}/events?after_seq={page['next_after_seq']}", headers=api.alice
    ).json()
    assert rest["events"][0]["seq"] == 3


def test_sessions_are_private_to_their_caller(api):
    sid = run(api).json()["session_id"]
    assert api.get(f"/sessions/{sid}", headers=api.bob).status_code == 404
    assert run(api, session_id=sid, headers=api.bob).status_code == 404
    listed = api.get("/apps/gpt-5-4/users/u1/sessions", headers=api.alice).json()
    assert [s["session_id"] for s in listed["sessions"]] == [sid]


def test_chosen_session_id_and_request_idempotency(api):
    a = run(api, session_id="run-0123456789abcdef-a1", request_id="r1").json()
    b = run(api, session_id="run-0123456789abcdef-a1", request_id="r1").json()
    assert a["session_id"] == "run-0123456789abcdef-a1"
    assert a["job"]["job_id"] == b["job"]["job_id"]


def test_async_run_and_job_polling(api):
    accepted = run(api, mode="async")
    assert accepted.status_code in (200, 202)
    job_id = accepted.json()["job"]["job_id"]
    for _ in range(400):
        job = api.get(f"/jobs/{job_id}", headers=api.alice).json()
        if job["state"] == "done":
            break
        time.sleep(0.05)
    assert job["state"] == "done" and job["status"] == "completed"


def test_run_sse_streams_the_turn(api):
    with api.stream(
        "POST",
        "/run_sse",
        headers=api.alice,
        json={"app": "gpt-5-4", "user_id": "u1", "message": "a shirt"},
    ) as r:
        text = "".join(r.iter_text())
    names = [line[len("event: ") :] for line in text.splitlines() if line.startswith("event: ")]
    assert names[0] == "user_message" and names[-1] == "invocation_end"


def test_unknown_app_missing_key_cap_and_bad_bodies(api):
    assert run(api, app="nobody").json()["error"] == "unknown_app"
    haiku = run(api, app="haiku")
    assert haiku.status_code == 409 and haiku.json()["error"] == "no_key_cap"
    assert run(api, extra_field=1).status_code == 422
    assert run(api, run_options={"max_model_calls": 0}).status_code == 422


def test_max_model_calls_is_passed_through(api):
    body = run(api, run_options={"max_model_calls": 1}).json()
    assert body["result"]["status"] == "step_limit"
    assert body["result"]["last_finish_reason"] == "tool_calls"


def test_the_trajectory_through_the_api(api):
    body = run(api).json()
    events = body["events"]
    assert [e["type"] for e in events] == [
        "user_message",
        "model_call",
        "tool_call",
        "tool_result",
        "model_call",
        "agent_message",
        "invocation_end",
    ]
    call, result = events[2]["payload"], events[3]
    assert call["tool_name"] == "search_catalog" and call["arguments"]["catalog"]["query"]
    assert result["payload"]["call_id"] == call["call_id"] and result["raw_ref"]
    assert result["payload"]["is_error"] is False  # the real ucp-mcp accepted the arguments
    session = api.get(f"/sessions/{body['session_id']}", headers=api.alice).json()
    [turn] = session["invocations"]
    assert (turn["steps"], turn["tool_calls"]) == (2, 1) and turn["cost_usd"] > 0
    assert api.get(f"/sessions/{body['session_id']}/otel", headers=api.alice).status_code == 404
