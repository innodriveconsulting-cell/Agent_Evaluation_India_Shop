"""Audit an experiment: is every run's record complete and does it agree with the registry?

Read through the agent's API only (``GET /sessions/{id}``, ``GET /sessions/{id}/events``), so
it needs a caller key, not access to the backend schema. For each run's last attempt:

Registry against backend
- the session exists, on the run's app and user;
- turns: a done run sent every planned turn (fewer only when it ended by ``context_overflow``);
  each turn the registry recorded has its invocation in the session, same turn number,
  status and cost;
- the session has no turn the registry does not know.

The record itself
- events: ``seq`` has no gaps, one ``session_created`` first;
- per turn: one ``user_message`` whose text is the message the registry sent, one
  ``invocation_end`` as the turn's last event with the turn's status; every ``model_call``
  names its raw request and response; every ``tool_call`` has a ``tool_result`` with the same
  call id, and every result names its raw body.

Runs stopped before they started (no session) are counted, not audited.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from exp_server import registry as reg
from exp_server.client import AgentClient, BackendUnavailableError, ContractError
from exp_server.report import run_rows

COST_TOLERANCE: Final = 1e-6
SHORT_ENDING: Final = frozenset({"context_overflow", "error", "infra_error", "budget_blocked"})


@dataclass
class RunAudit:
    """One run's audit."""

    run_id: str
    session_id: str | None
    problems: list[str] = field(default_factory=list)
    events: int = 0
    turns: int = 0

    @property
    def ok(self) -> bool:
        """No problem found."""
        return not self.problems


@dataclass
class Audit:
    """The experiment's audit."""

    config_id: str
    runs: list[RunAudit] = field(default_factory=list)
    not_started: int = 0

    @property
    def ok(self) -> bool:
        """Every audited run is complete and agrees with the registry."""
        return all(r.ok for r in self.runs)

    def summary(self) -> str:
        """One line."""
        bad = sum(1 for r in self.runs if not r.ok)
        events = sum(r.events for r in self.runs)
        turns = sum(r.turns for r in self.runs)
        return (
            f"{self.config_id}: {len(self.runs)} runs audited ({turns} turns, {events} events), "
            f"{bad} with problems, {self.not_started} not started"
        )


def _text(message: Any) -> str:
    """The text parts of a contract message (``{"parts": [{"type": "text", ...}]}``)."""
    if not isinstance(message, dict):
        return ""
    return "".join(
        str(p.get("text", "")) for p in message.get("parts", []) if p.get("type") == "text"
    )


def check_events(
    events: list[dict[str, Any]], expected: Mapping[str, dict[str, Any]]
) -> list[str]:
    """Problems in a session's events; ``expected`` maps invocation id to the registry turn."""
    problems: list[str] = []
    if not events:
        return ["events: none"]
    seqs = [int(e["seq"]) for e in events]
    if seqs != list(range(seqs[0], seqs[0] + len(seqs))):
        problems.append("events: seq has gaps or is out of order")
    if events[0].get("type") != "session_created":
        problems.append("events: the first event is not session_created")
    by_inv: dict[str, list[dict[str, Any]]] = {}
    for e in events:
        if e.get("invocation_id"):
            by_inv.setdefault(str(e["invocation_id"]), []).append(e)
    for inv_id, turn in expected.items():
        mine = by_inv.get(inv_id, [])
        types = Counter(str(e["type"]) for e in mine)
        where = f"turn {turn['turn_no']} ({inv_id})"
        if types["user_message"] != 1:
            problems.append(f"{where}: {types['user_message']} user_message events")
        else:
            sent = next(e for e in mine if e["type"] == "user_message")
            if _text(sent["payload"].get("message")) != turn["message"]:
                problems.append(f"{where}: the stored user message differs from the one sent")
        if types["invocation_end"] != 1 or not mine or mine[-1]["type"] != "invocation_end":
            problems.append(f"{where}: invocation_end missing, repeated or not last")
        else:
            status = mine[-1]["payload"].get("status")
            if turn.get("status") and status != turn["status"]:
                problems.append(f"{where}: invocation_end {status}, registry {turn['status']}")
        for e in mine:
            if e["type"] == "model_call":
                p = e["payload"]
                if not p.get("raw_request_ref") or not p.get("raw_response_ref"):
                    problems.append(f"{where}: model_call seq {e['seq']} without raw bodies")
            if e["type"] == "tool_result" and not e.get("raw_ref"):
                problems.append(f"{where}: tool_result seq {e['seq']} without raw body")
        calls = [str(e["payload"].get("call_id")) for e in mine if e["type"] == "tool_call"]
        results = [str(e["payload"].get("call_id")) for e in mine if e["type"] == "tool_result"]
        if Counter(calls) != Counter(results):
            problems.append(f"{where}: tool calls and results do not pair by call id")
    unknown = sorted(set(by_inv) - set(expected))
    if unknown:
        problems.append(f"events: turns the registry does not know: {', '.join(unknown)}")
    return problems


async def audit_run(client: AgentClient, run: reg.Row, turns: list[reg.Row]) -> RunAudit:
    """Audit one run's last attempt."""
    result = RunAudit(run_id=str(run["run_id"]), session_id=run["session_id"])
    sid = str(run["session_id"])
    try:
        session = await client.get_session(sid)
        events = await client.get_events(sid)
    except (ContractError, BackendUnavailableError) as exc:
        result.problems.append(f"session {sid}: cannot be read ({exc})")
        return result
    result.events = len(events)
    if session.get("app") != run["app"] or session.get("user_id") != run["user_id"]:
        result.problems.append(
            f"session: app/user {session.get('app')}/{session.get('user_id')}, "
            f"registry {run['app']}/{run['user_id']}"
        )
    sent = [t for t in turns if t["invocation_id"]]
    result.turns = len(sent)
    if (
        run["status"] == "done"
        and len(sent) != int(run["turns_planned"])
        and run["last_status"] not in SHORT_ENDING
    ):
        result.problems.append(f"turns: {len(sent)} sent, {run['turns_planned']} planned")
    invs = {str(i["invocation_id"]): i for i in session.get("invocations", [])}
    expected: dict[str, dict[str, Any]] = {}
    for t in sent:
        inv = invs.get(str(t["invocation_id"]))
        where = f"turn {t['turn_no']}"
        if inv is None:
            result.problems.append(f"{where}: invocation {t['invocation_id']} not in the session")
            continue
        if int(inv["turn_no"]) != int(t["turn_no"]):
            result.problems.append(f"{where}: the backend has it as turn {inv['turn_no']}")
        if t["status"] and inv.get("status") != t["status"]:
            result.problems.append(f"{where}: status {inv.get('status')}, registry {t['status']}")
        if (
            t["cost_usd"] is not None
            and inv.get("cost_usd") is not None
            and abs(float(inv["cost_usd"]) - float(t["cost_usd"])) > COST_TOLERANCE
        ):
            result.problems.append(
                f"{where}: cost {inv['cost_usd']}, registry {float(t['cost_usd'])}"
            )
        expected[str(t["invocation_id"])] = dict(t)
    extra = sorted(set(invs) - set(expected))
    if extra:
        result.problems.append(f"session: turns the registry does not know: {', '.join(extra)}")
    result.problems.extend(check_events(events, expected))
    return result


async def audit_experiment(
    conn: reg.Conn, config_id: str, clients: Mapping[str, AgentClient], concurrency: int = 4
) -> Audit:
    """Audit every run of an experiment (``concurrency`` sessions read at once)."""
    if await reg.experiment(conn, config_id) is None:
        raise ValueError(f"no experiment {config_id}")
    audit = Audit(config_id=config_id)
    rows = await run_rows(conn, config_id)
    started = [r for r in rows if r["session_id"]]
    audit.not_started = len(rows) - len(started)
    turns = await reg.fetch_all(
        conn,
        f"""SELECT t.* FROM {reg.S}.attempt_turns t JOIN {reg.S}.runs r
              ON t.session_id = r.last_session_id
            WHERE r.config_id = %s ORDER BY t.session_id, t.turn_no""",
        (config_id,),
    )
    by_session: dict[str, list[reg.Row]] = {}
    for t in turns:
        by_session.setdefault(str(t["session_id"]), []).append(t)
    gate = asyncio.Semaphore(concurrency)

    async def one(run: reg.Row) -> RunAudit:
        async with gate:
            return await audit_run(
                clients[str(run["backend"])], run, by_session.get(str(run["session_id"]), [])
            )

    audit.runs = list(await asyncio.gather(*(one(r) for r in started)))
    return audit
