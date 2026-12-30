from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import arun
from exp_server.audit import Audit, audit_experiment, check_events
from exp_server.db import connect
from fake_backend import FakeBackend
from test_runner import BASE_SPEC, make

Events = list[dict[str, Any]]


def audited(tmp_path: Path, db_url: str, fake: FakeBackend, **spec: Any) -> Audit:
    h = make(tmp_path, db_url, {"env-v0": fake}, **spec)

    async def go() -> Audit:
        config_id = await h.enqueue()
        await h.run(config_id)
        conn = await connect(db_url)
        clients = h.clients()
        try:
            return await audit_experiment(conn, config_id, clients)
        finally:
            for c in clients.values():
                await c.aclose()
            await conn.close()

    return arun(go())


def problems(audit: Audit) -> list[str]:
    return [p for r in audit.runs for p in r.problems]


def test_clean_experiment_passes(tmp_path: Path, db_url: str) -> None:
    audit = audited(tmp_path, db_url, FakeBackend())
    assert audit.ok, problems(audit)
    assert len(audit.runs) == 8 and audit.not_started == 0
    assert audit.summary().endswith("(8 turns, 64 events), 0 with problems, 0 not started")


def test_multi_turn_passes(tmp_path: Path, db_url: str) -> None:
    audit = audited(
        tmp_path, db_url, FakeBackend(), mode="multi_turn", request_ids=["m01"], repeats=1
    )
    assert audit.ok, problems(audit)
    assert sum(r.turns for r in audit.runs) == 2 * 3


def test_paging_reads_every_event(tmp_path: Path, db_url: str) -> None:
    h = make(tmp_path, db_url, {"env-v0": FakeBackend()}, mode="multi_turn",
             request_ids=["m01"], repeats=1, agents=[BASE_SPEC["agents"][0]])  # fmt: skip

    async def go() -> int:
        config_id = await h.enqueue()
        await h.run(config_id)
        client = h.clients()["env-v0"]
        try:
            sid = next(iter(h.fakes["env-v0"].sessions))
            return len(await client.get_events(sid, page=4))
        finally:
            await client.aclose()

    assert arun(go()) == 1 + 3 * 7


def corrupt_with(fn: Any) -> FakeBackend:
    return FakeBackend(corrupt=lambda sid, events: fn(events))


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        (lambda ev: [e for e in ev if e["type"] != "tool_result"], "do not pair by call id"),
        (lambda ev: [e for e in ev if e["type"] != "invocation_end"], "invocation_end missing"),
        (lambda ev: ev[:3] + ev[4:], "seq has gaps"),
        (
            lambda ev: [
                {**e, "payload": {"message": {"parts": [{"type": "text", "text": "other"}]}}}
                if e["type"] == "user_message" else e
                for e in ev
            ],
            "user message differs",
        ),
        (
            lambda ev: [
                {**e, "payload": {"raw_request_ref": None}} if e["type"] == "model_call" else e
                for e in ev
            ],
            "without raw bodies",
        ),
        (
            lambda ev: [
                {**e, "payload": {**e["payload"], "status": "step_limit"}}
                if e["type"] == "invocation_end" else e
                for e in ev
            ],
            "invocation_end step_limit, registry completed",
        ),
    ],
)  # fmt: skip
def test_damaged_record_is_found(tmp_path: Path, db_url: str, damage: Any, expected: str) -> None:
    audit = audited(tmp_path, db_url, corrupt_with(damage), request_ids=["q01"], repeats=1,
                    agents=[BASE_SPEC["agents"][0]])  # fmt: skip
    assert not audit.ok
    assert any(expected in p for p in problems(audit)), problems(audit)


def test_registry_and_backend_disagree_on_cost(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend()
    h = make(tmp_path, db_url, {"env-v0": fake}, request_ids=["q01"], repeats=1,
             agents=[BASE_SPEC["agents"][0]])  # fmt: skip

    async def go() -> Audit:
        config_id = await h.enqueue()
        await h.run(config_id)
        fake.cost_usd = 0.5  # the backend now reports another cost than the runner recorded
        conn = await connect(db_url)
        clients = h.clients()
        try:
            return await audit_experiment(conn, config_id, clients)
        finally:
            for c in clients.values():
                await c.aclose()
            await conn.close()

    audit = arun(go())
    assert any("cost 0.5, registry 0.01" in p for p in problems(audit)), problems(audit)


def test_unknown_turn_in_the_session_is_found() -> None:
    events: Events = [
        {"seq": 0, "type": "session_created", "invocation_id": None, "payload": {}},
        {"seq": 1, "type": "user_message", "invocation_id": "inv-x", "payload": {}},
    ]
    assert any("does not know: inv-x" in p for p in check_events(events, {}))
    assert check_events([], {}) == ["events: none"]
