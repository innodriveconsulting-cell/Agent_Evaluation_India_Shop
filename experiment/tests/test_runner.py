from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import arun
from exp_server import registry as reg
from exp_server.client import AgentClient
from exp_server.db import connect, migrate
from exp_server.runner import Runner, RunnerSettings, environment_changes, finish_snapshots
from exp_server.validate import validate
from fake_backend import FakeBackend

FAST = RunnerSettings(poll_s=0.0, turn_timeout_s=5.0, stale_s=60.0)
REQUESTS = {
    "request_set_version": 1,
    "name": "t-set",
    "version": "0.1.0",
    "requests": [
        {"id": "q01", "turns": ["one"], "meta": {"kind": "a"}},
        {"id": "q02", "turns": ["two"]},
        {"id": "m01", "turns": ["first", "second", "third"]},
    ],
}
BASE_SPEC: dict[str, Any] = {
    "spec_version": 1,
    "name": "t-exp",
    "mode": "single_turn",
    "user_source": "scripted",
    "requests": "t-set@0.1.0",
    "request_ids": ["q01", "q02"],
    "agents": [
        {"profile": "haiku@0.2.0", "backend": "env-v0"},
        {"profile": "gpt-5-4@0.1.0", "backend": "env-v0"},
    ],
    "repeats": 2,
    "seed": 7,
    "concurrency": 3,
    "budget_usd": 5,
    "run_options": {"max_model_calls": 5},
}


def write(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


class Harness:
    """A spec on disk, fake backends, and helpers to enqueue and run it."""

    def __init__(
        self, tmp: Path, db_url: str, spec: dict[str, Any], fakes: dict[str, FakeBackend]
    ):
        self.db_url = db_url
        self.fakes = fakes
        self.registry = tmp / "registry"
        write(self.registry / "requests" / "t-set" / "0.1.0.yaml", REQUESTS)
        self.spec_path = write(tmp / "spec.yaml", spec)
        backends = {
            name: {"url": f"http://{name}", "caller_key_env": "K", "records_schema": "agent_lc_v1"}
            for name in fakes
        }
        self.backends_path = write(tmp / "backends.yaml", {"backends": backends})
        self.by_url = {f"http://{name}": fake for name, fake in fakes.items()}

    def fetch(self, url: str) -> dict[str, Any]:
        return self.by_url[url].fetch(url)

    def validation(self):  # noqa: ANN201
        result = validate(
            self.spec_path, self.backends_path, self.registry, fetch=self.fetch, env={"K": "k"}
        )
        assert result.ok, result.errors
        return result

    def clients(self) -> dict[str, AgentClient]:
        return {
            name: AgentClient(f"http://{name}", "k", transport=fake.transport(), retry_delay_s=0)
            for name, fake in self.fakes.items()
        }

    async def enqueue(self) -> str:
        conn = await connect(self.db_url)
        try:
            config_id, created = await reg.enqueue(conn, self.validation())
            assert created
            return config_id
        finally:
            await conn.close()

    async def run(self, config_id: str, runner_id: str = "r1") -> dict[str, int]:
        conn = await connect(self.db_url)
        clients = self.clients()
        try:
            counts = await Runner(
                conn, config_id, clients, runner_id=runner_id, settings=FAST
            ).run()
            await finish_snapshots(conn, config_id, self.fetch)
            return counts
        finally:
            for c in clients.values():
                await c.aclose()
            await conn.close()

    async def rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        conn = await connect(self.db_url)
        try:
            return await reg.fetch_all(conn, sql, params)
        finally:
            await conn.close()


def make(tmp_path: Path, db_url: str, fakes: dict[str, FakeBackend] | None = None,
         **spec: Any) -> Harness:  # fmt: skip
    return Harness(tmp_path, db_url, {**BASE_SPEC, **spec}, fakes or {"env-v0": FakeBackend()})


def test_single_turn_runs_every_cell_once(tmp_path: Path, db_url: str) -> None:
    h = make(tmp_path, db_url)

    async def go() -> None:
        config_id = await h.enqueue()
        counts = await h.run(config_id)
        assert counts == {"done": 8}
        runs = await h.rows("SELECT * FROM exp_v0.runs ORDER BY position")
        assert {(r["agent_key"], r["request_id"], r["repeat_index"]) for r in runs} == {
            (f"env-v0:{p}", q, n)
            for p in ("haiku@0.2.0", "gpt-5-4@0.1.0")
            for q in ("q01", "q02")
            for n in (0, 1)
        }
        assert all(r["attempts"] == 1 and r["last_status"] == "completed" for r in runs)
        assert all(r["last_session_id"] == f"{r['run_id']}-a1" for r in runs)
        assert runs[0]["request_meta"] in ({"kind": "a"}, {})
        turns = await h.rows("SELECT * FROM exp_v0.attempt_turns")
        assert len(turns) == 8
        assert all(t["invocation_id"] and float(t["cost_usd"]) == 0.01 for t in turns)
        assert all(t["request_id"] == f"{t['session_id']}:1" for t in turns)
        exp = (await h.rows("SELECT * FROM exp_v0.experiments"))[0]
        assert exp["status"] == "finished" and exp["environment_changed"] is False
        snaps = await h.rows("SELECT phase FROM exp_v0.environment_snapshots ORDER BY phase")
        assert [s["phase"] for s in snaps] == ["end", "start"]
        assert h.fakes["env-v0"].runs_sent() == 8
        sessions = h.fakes["env-v0"].sessions
        assert {s["app"] for s in sessions.values()} == {"haiku", "gpt-5-4"}

    arun(go())


def test_enqueue_is_idempotent_and_order_is_seeded(tmp_path: Path, db_url: str) -> None:
    h = make(tmp_path, db_url)

    async def go() -> None:
        config_id = await h.enqueue()
        conn = await connect(db_url)
        try:
            again, created = await reg.enqueue(conn, h.validation())
        finally:
            await conn.close()
        assert (again, created) == (config_id, False)
        runs = await h.rows("SELECT agent_key FROM exp_v0.runs ORDER BY position")
        keys = [r["agent_key"] for r in runs]
        assert len(keys) == 8
        assert keys != sorted(keys), "agents interleave"

    arun(go())


def test_multi_turn_sends_turns_in_order_after_each_reply(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(
        script=lambda app, sid, n: "step_limit" if n == 1 else "completed", polls_to_finish=3
    )
    h = make(tmp_path, db_url, {"env-v0": fake}, mode="multi_turn", request_ids=["m01"],
             repeats=1)  # fmt: skip

    async def go() -> None:
        config_id = await h.enqueue()
        assert await h.run(config_id) == {"done": 2}
        for session in fake.sessions:
            assert fake.messages(session) == ["first", "second", "third"]
        # turn n+1 is sent only after turn n's job finished
        for job in fake.jobs.values():
            assert job["state"] == "done"
        turns = await h.rows("SELECT * FROM exp_v0.attempt_turns ORDER BY session_id, turn_no")
        assert [t["status"] for t in turns[:3]] == ["step_limit", "completed", "completed"]

    arun(go())


def test_infra_error_gets_a_new_session(tmp_path: Path, db_url: str) -> None:
    def script(app: str, sid: str, n: int) -> str:
        return "infra_error" if sid.endswith("-a1") and app == "haiku" else "completed"

    fake = FakeBackend(script=script)
    h = make(tmp_path, db_url, {"env-v0": fake})

    async def go() -> None:
        config_id = await h.enqueue()
        assert await h.run(config_id) == {"done": 8}
        haiku = await h.rows("SELECT * FROM exp_v0.runs WHERE agent_key = 'env-v0:haiku@0.2.0'")
        assert all(r["attempts"] == 2 and r["last_session_id"].endswith("-a2") for r in haiku)
        attempts = await h.rows("SELECT status, count(*) AS n FROM exp_v0.attempts GROUP BY 1")
        assert {a["status"]: a["n"] for a in attempts} == {"infra_error": 4, "done": 8}

    arun(go())


def test_run_fails_after_max_attempts(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(script=lambda app, sid, n: "infra_error")
    h = make(tmp_path, db_url, {"env-v0": fake}, request_ids=["q01"], repeats=1,
             agents=[BASE_SPEC["agents"][0]],
             stop_rules={"max_attempts_per_run": 2, "max_infra_failures": 10})  # fmt: skip

    async def go() -> None:
        config_id = await h.enqueue()
        assert await h.run(config_id) == {"failed": 1}
        run = (await h.rows("SELECT * FROM exp_v0.runs"))[0]
        assert run["last_status"] == "max_attempts" and run["attempts"] == 2

    arun(go())


def test_too_many_infra_failures_stop_the_experiment(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(script=lambda app, sid, n: "infra_error")
    h = make(tmp_path, db_url, {"env-v0": fake}, concurrency=1,
             stop_rules={"max_attempts_per_run": 3, "max_infra_failures": 2})  # fmt: skip

    async def go() -> None:
        config_id = await h.enqueue()
        counts = await h.run(config_id)
        assert counts.get("stopped") == 8
        exp = (await h.rows("SELECT * FROM exp_v0.experiments"))[0]
        assert exp["status"] == "stopped" and exp["stop_reason"] == "max_infra_failures"

    arun(go())


def test_error_turn_fails_the_run_and_ends_the_conversation(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(script=lambda app, sid, n: "error")
    h = make(tmp_path, db_url, {"env-v0": fake}, mode="multi_turn", request_ids=["m01"],
             repeats=1, agents=[BASE_SPEC["agents"][0]])  # fmt: skip

    async def go() -> None:
        config_id = await h.enqueue()
        assert await h.run(config_id) == {"failed": 1}
        assert fake.runs_sent() == 1

    arun(go())


def test_budget_stops_the_experiment(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(cost_usd=0.30)
    # reserve per turn = 0.02 x 5 calls = 0.10: the 4th turn would need 0.90 + 0.10 > 0.95
    h = make(tmp_path, db_url, {"env-v0": fake}, budget_usd=0.95, concurrency=1)

    async def go() -> None:
        config_id = await h.enqueue()
        counts = await h.run(config_id)
        assert counts["done"] == 3 and counts["stopped"] == 5
        exp = (await h.rows("SELECT * FROM exp_v0.experiments"))[0]
        assert exp["status"] == "stopped" and exp["stop_reason"].startswith("budget")
        conn = await connect(db_url)
        try:
            assert await reg.spent_usd(conn, config_id) == pytest.approx(0.90)
        finally:
            await conn.close()

    arun(go())


def test_budget_blocked_stops_only_that_agent(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(
        script=lambda app, sid, n: "budget_blocked" if app == "haiku" else "completed"
    )
    h = make(tmp_path, db_url, {"env-v0": fake}, concurrency=1)

    async def go() -> None:
        config_id = await h.enqueue()
        await h.run(config_id)
        agents = await h.rows(
            "SELECT agent_key, status, stop_reason FROM exp_v0.experiment_agents"
        )
        by_key = {a["agent_key"]: a for a in agents}
        assert by_key["env-v0:haiku@0.2.0"]["status"] == "stopped"
        assert by_key["env-v0:haiku@0.2.0"]["stop_reason"] == "budget_blocked"
        assert by_key["env-v0:gpt-5-4@0.1.0"]["status"] == "active"
        runs = await h.rows("SELECT agent_key, status FROM exp_v0.runs")
        assert {r["status"] for r in runs if "gpt" in r["agent_key"]} == {"done"}
        assert {r["status"] for r in runs if "haiku" in r["agent_key"]} == {"stopped"}

    arun(go())


def test_no_key_cap_refusal_stops_the_agent(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(
        script=lambda app, sid, n: ("http", 409, "no_key_cap") if app == "gpt-5-4" else "completed"
    )
    h = make(tmp_path, db_url, {"env-v0": fake}, concurrency=1)

    async def go() -> None:
        config_id = await h.enqueue()
        await h.run(config_id)
        agents = await h.rows("SELECT agent_key, stop_reason FROM exp_v0.experiment_agents")
        assert {a["agent_key"]: a["stop_reason"] for a in agents} == {
            "env-v0:gpt-5-4@0.1.0": "no_key_cap",
            "env-v0:haiku@0.2.0": None,
        }
        turns = await h.rows("SELECT * FROM exp_v0.attempt_turns WHERE http_status IS NOT NULL")
        assert turns and turns[0]["http_status"] == 409

    arun(go())


def test_unauthorized_stops_the_experiment(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(script=lambda app, sid, n: ("http", 401, "unauthorized"))
    h = make(tmp_path, db_url, {"env-v0": fake}, concurrency=1)

    async def go() -> None:
        config_id = await h.enqueue()
        counts = await h.run(config_id)
        assert counts == {"stopped": 8}
        exp = (await h.rows("SELECT * FROM exp_v0.experiments"))[0]
        assert exp["stop_reason"].startswith("unauthorized")

    arun(go())


def test_resume_after_crash_does_not_resend(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(polls_to_finish=2)
    h = make(tmp_path, db_url, {"env-v0": fake}, mode="multi_turn", request_ids=["m01"],
             repeats=1, agents=[BASE_SPEC["agents"][0]])  # fmt: skip

    async def go() -> None:
        config_id = await h.enqueue()
        run = (await h.rows("SELECT * FROM exp_v0.runs"))[0]
        sid = f"{run['run_id']}-a1"
        # A runner crashed: it claimed the run, finished turn 1, sent turn 2, then died.
        clients = h.clients()
        client = clients["env-v0"]
        await client.create_session("haiku", run["user_id"], sid)
        conn = await connect(db_url)
        try:
            await conn.execute(
                "UPDATE exp_v0.runs SET status = 'claimed', claimed_by = 'dead', "
                "heartbeat_at = now() - interval '1 hour' WHERE run_id = %s",
                (run["run_id"],),
            )
            await reg.open_attempt(conn, run["run_id"], 1, sid, "dead")
            for turn_no, message in ((1, "first"), (2, "second")):
                out = await client.send_turn(
                    app="haiku", user_id=run["user_id"], session_id=sid, message=message,
                    request_id=f"{sid}:{turn_no}", run_options={},
                )  # fmt: skip
                await reg.start_turn(conn, sid, turn_no, f"{sid}:{turn_no}", message)
                await reg.turn_sent(conn, sid, turn_no, out["job"]["job_id"], out["invocation_id"])
                if turn_no == 1:
                    job = out["job"]
                    while job["state"] != "done":
                        job = await client.get_job(job["job_id"])
                    await reg.finish_turn(conn, sid, 1, job_state="done", status="completed")
        finally:
            await conn.close()
            await client.aclose()
        sent_before = fake.runs_sent()

        assert await h.run(config_id) == {"done": 1}
        assert fake.messages(sid) == ["first", "second", "third"]
        assert len(fake.sessions) == 1
        assert len(fake.jobs) == 3, "turn 2 was not queued twice"
        # resume re-sent turn 2 with the same request_id (answered from the existing job)
        assert fake.runs_sent() == sent_before + 2
        attempts = await h.rows("SELECT * FROM exp_v0.attempts")
        assert len(attempts) == 1 and attempts[0]["status"] == "done"

    arun(go())


def test_two_backends_interleave(tmp_path: Path, db_url: str) -> None:
    v1 = FakeBackend()
    v1.health["mcp"]["catalog_version"] = "cv-v1"
    fakes = {"env-v0": FakeBackend(), "env-v1": v1}
    h = make(tmp_path, db_url, fakes, agents=[
        {"profile": "haiku@0.2.0", "backend": "env-v0"},
        {"profile": "haiku@0.2.0", "backend": "env-v1"},
    ], repeats=3)  # fmt: skip

    async def go() -> None:
        config_id = await h.enqueue()
        assert await h.run(config_id) == {"done": 12}
        assert fakes["env-v0"].runs_sent() == 6 and v1.runs_sent() == 6
        snaps = await h.rows(
            "SELECT backend, catalog_version FROM exp_v0.environment_snapshots "
            "WHERE phase = 'start' ORDER BY backend"
        )
        assert [(s["backend"], s["catalog_version"]) for s in snaps] == [
            ("env-v0", "cv-e414031f1dda"),
            ("env-v1", "cv-v1"),
        ]
        order = await h.rows("SELECT agent_key FROM exp_v0.runs ORDER BY position")
        first_half = {r["agent_key"] for r in order[:6]}
        assert first_half == {"env-v0:haiku@0.2.0", "env-v1:haiku@0.2.0"}

    arun(go())


def test_environment_change_is_detected(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend()
    h = make(tmp_path, db_url, {"env-v0": fake})

    async def go() -> None:
        config_id = await h.enqueue()
        fake.health["mcp"]["index_hash"] = "changed"
        fake.health["profiles"][0]["hash"] = "prof-new"
        conn = await connect(db_url)
        try:
            changes, _ = await environment_changes(conn, config_id, h.fetch)
        finally:
            await conn.close()
        assert any("index_hash 326b8066 -> changed" in c for c in changes)
        assert any("profile prof-h2 -> prof-new" in c for c in changes)

    arun(go())


def test_migrate_is_idempotent(db_url: str) -> None:
    async def go() -> None:
        conn = await connect(db_url)
        try:
            assert await migrate(conn) == []
        finally:
            await conn.close()

    arun(go())
