from __future__ import annotations

import csv
import io
from pathlib import Path

from conftest import arun
from exp_server.db import connect
from exp_server.report import RUN_COLUMNS, build_report, run_rows, runs_csv
from fake_backend import FakeBackend
from test_runner import BASE_SPEC, make


def retry_haiku_once(app: str, sid: str, n: int) -> str:
    return "infra_error" if sid.endswith("-a1") and app == "haiku" else "completed"


def test_run_list_points_at_the_last_attempt(tmp_path: Path, db_url: str) -> None:
    h = make(tmp_path, db_url, {"env-v0": FakeBackend(script=retry_haiku_once)})

    async def go() -> None:
        config_id = await h.enqueue()
        await h.run(config_id)
        conn = await connect(db_url)
        try:
            rows = await run_rows(conn, config_id)
        finally:
            await conn.close()
        parsed = list(csv.DictReader(io.StringIO(runs_csv(rows))))
        assert len(parsed) == 8
        assert list(parsed[0]) == list(RUN_COLUMNS)
        assert [int(r["position"]) for r in parsed] == list(range(8))
        for r in parsed:
            assert r["records_schema"] == "agent_lc_v1"
            assert r["invocation_ids"].startswith("inv-") and ";" not in r["invocation_ids"]
            assert r["turn_statuses"] == "completed" and r["turns_sent"] == "1"
            assert r["cost_usd"] == "0.010000"
            if r["app"] == "haiku":
                assert r["session_id"] == f"{r['run_id']}-a2"
                assert r["all_session_ids"] == f"{r['run_id']}-a1;{r['run_id']}-a2"
                assert r["cost_usd_all_attempts"] == "0.020000"
            else:
                assert r["all_session_ids"] == r["session_id"] == f"{r['run_id']}-a1"
        assert {r["request_meta"] for r in parsed} == {'{"kind": "a"}', "{}"}

    arun(go())


def test_x_runs_view_has_the_run_list_columns(db_url: str) -> None:
    async def go() -> list[str]:
        conn = await connect(db_url)
        try:
            cur = await conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'exp_v0' AND table_name = 'x_runs' ORDER BY ordinal_position"
            )
            return [str(r[0]) for r in await cur.fetchall()]
        finally:
            await conn.close()

    assert arun(go()) == ["config_id", *RUN_COLUMNS]


def test_run_list_multi_turn_has_one_invocation_per_turn(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(script=lambda app, sid, n: "step_limit" if n == 2 else "completed")
    h = make(tmp_path, db_url, {"env-v0": fake}, mode="multi_turn", request_ids=["m01"],
             repeats=1, agents=[BASE_SPEC["agents"][0]])  # fmt: skip

    async def go() -> None:
        config_id = await h.enqueue()
        await h.run(config_id)
        conn = await connect(db_url)
        try:
            (row,) = await run_rows(conn, config_id)
        finally:
            await conn.close()
        assert row["turn_statuses"] == "completed;step_limit;completed"
        invs = row["invocation_ids"].split(";")
        assert len(invs) == 3 and len(set(invs)) == 3
        assert row["turns_sent"] == row["turns_planned"] == 3

    arun(go())


def test_report_says_what_ran_and_where(tmp_path: Path, db_url: str) -> None:
    h = make(tmp_path, db_url, {"env-v0": FakeBackend(script=retry_haiku_once)})

    async def go() -> str:
        config_id = await h.enqueue()
        await h.run(config_id)
        conn = await connect(db_url)
        try:
            return await build_report(conn, config_id)
        finally:
            await conn.close()

    text = arun(go())
    assert "# Experiment t-exp" in text
    assert "**8 runs = 2 requests x 2 agents x 2 repeats** (single_turn, scripted)" in text
    assert "turns of last attempts: completed 8;" in text
    assert "runs: done 8;" in text
    assert "spent (all attempts) $0.1200 of $5.00" in text
    assert "| `env-v0:haiku@0.2.0` | `prof-h2` | active | done 4 | completed 4 | $0.0800 |" in text
    assert text.count("-a2`") == 4  # the retried runs are listed with their last session
    assert "Unchanged from start to end." in text
    assert "SELECT * FROM agent_lc_v1.x_events       WHERE session_id = '<session_id>'" in text


def test_report_of_a_stopped_experiment(tmp_path: Path, db_url: str) -> None:
    fake = FakeBackend(script=lambda app, sid, n: ("http", 401, "unauthorized"))
    h = make(tmp_path, db_url, {"env-v0": fake}, concurrency=1)

    async def go() -> str:
        config_id = await h.enqueue()
        await h.run(config_id)
        conn = await connect(db_url)
        try:
            return await build_report(conn, config_id)
        finally:
            await conn.close()

    text = arun(go())
    assert "- Status: **stopped** (unauthorized: refused: unauthorized)" in text
    assert "runs: stopped 8" in text
