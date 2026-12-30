"""``check-session``: what one or more sessions left in the database, checked (agent-contract@2).

For each session: the turns and their statuses; the trajectory (events by type, in order);
every model call with both raw bodies (request and response) present; every tool call with
exactly one result after it, and every result with its raw body; every raw body restoring to
its sha256; no raw body stored twice; LangGraph's checkpoints for the thread; the cost.
Read only; prints no connection string and no payload body.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent_lc.service.db import connect, sql_for
from agent_lc.service.rawdata import verify

_SESSION = "SELECT app, user_id, profile_hash, turns FROM {agent}.sessions WHERE session_id = %s"
_TURNS = """
SELECT turn_no, status, steps, tool_calls, cost_usd FROM {agent}.x_invocations
WHERE session_id = %s ORDER BY turn_no
"""
_EVENTS = """
SELECT seq, turn_no, type, payload, raw_ref FROM {agent}.events
WHERE session_id = %s ORDER BY seq
"""
_RAW = "SELECT ref, sha256, encoding, body FROM {agent}.raw_payloads WHERE session_id = %s"
_CHECKPOINTS = "SELECT count(*) FROM {agent}.checkpoints WHERE thread_id = %s"


@dataclass
class SessionCheck:
    """The result for one session; ``problems`` is empty when everything is in place."""

    session_id: str
    lines: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def trajectory_problems(events: list[tuple[Any, ...]], raw: set[str]) -> list[str]:
    """Problems in the order and completeness of a session's events."""
    problems: list[str] = []
    open_calls: dict[str, int] = {}
    turn_ends: dict[int, int] = {}
    for seq, turn_no, kind, payload, raw_ref in events:
        if kind == "model_call":
            for key in ("raw_request_ref", "raw_response_ref"):
                if payload.get(key) not in raw:
                    problems.append(f"seq {seq}: model call {key} missing")
        elif kind == "tool_call":
            open_calls[str(payload.get("call_id"))] = seq
        elif kind == "tool_result":
            call_id = str(payload.get("call_id"))
            if open_calls.pop(call_id, None) is None:
                problems.append(f"seq {seq}: result for unknown or answered call {call_id}")
            if raw_ref not in raw:
                problems.append(f"seq {seq}: tool result body missing")
        elif kind == "invocation_end":
            turn_ends[turn_no] = turn_ends.get(turn_no, 0) + 1
    problems += [f"seq {s}: tool call {c} has no result" for c, s in open_calls.items()]
    problems += [f"turn {t}: {n} turn ends" for t, n in turn_ends.items() if n != 1]
    return problems


async def check_session(conn: Any, schema: str, session_id: str) -> SessionCheck:
    """Check one session's records."""
    out = SessionCheck(session_id)

    async def rows(template: str) -> list[tuple[Any, ...]]:
        cur = await conn.execute(sql_for(template, schema), (session_id,))
        return list(await cur.fetchall())

    session = await rows(_SESSION)
    if not session:
        out.problems.append("no such session")
        return out
    app, user_id, profile_hash, turns = session[0]
    out.lines.append(f"app {app}, user {user_id}, profile {profile_hash}, turns {turns}")
    total = 0.0
    for turn_no, status, steps, tool_calls, cost in await rows(_TURNS):
        total += float(cost or 0)
        out.lines.append(
            f"  turn {turn_no}: {status}, {steps} model calls, {tool_calls} tool calls, "
            f"${float(cost or 0):.4f}"
        )
    events = await rows(_EVENTS)
    counts: dict[str, int] = {}
    for _seq, _turn, kind, _payload, _ref in events:
        counts[kind] = counts.get(kind, 0) + 1
    out.lines.append("trajectory: " + ", ".join(f"{t} {n}" for t, n in sorted(counts.items())))
    if counts.get("invocation_end", 0) != turns:
        out.problems.append(f"{turns} turns but {counts.get('invocation_end', 0)} turn ends")

    raw_rows = await rows(_RAW)
    raw = {ref: (sha, enc, body) for ref, sha, enc, body in raw_rows}
    bad = [ref for ref, (sha, enc, body) in raw.items() if not verify(enc, body, sha)]
    shas = [sha for _ref, sha, _enc, _body in raw_rows]
    out.lines.append(
        f"raw bodies {len(raw)}, all restore to their sha256: {'yes' if not bad else 'no'}, "
        f"stored once: {'yes' if len(shas) == len(set(shas)) else 'no'}"
    )
    if bad:
        out.problems.append(f"{len(bad)} raw bodies do not match their sha256")
    if len(shas) != len(set(shas)):
        out.problems.append("a raw body is stored more than once")
    out.problems += trajectory_problems(events, set(raw))

    (checkpoints,) = (await rows(_CHECKPOINTS))[0]
    out.lines.append(f"LangGraph checkpoints for the thread: {checkpoints}")
    if turns and not checkpoints:
        out.problems.append("no LangGraph checkpoint for this thread")
    out.lines.append(f"cost ${total:.4f}")
    return out


async def run(url: str, schema: str, session_ids: list[str]) -> int:
    """Check every session and print the results; exit status 1 when any problem is found."""
    conn = await connect(url)
    failed = 0
    try:
        for session_id in session_ids:
            result = await check_session(conn, schema, session_id)
            print(f"session {session_id}")
            for line in result.lines:
                print(f"  {line}")
            for problem in result.problems:
                print(f"  PROBLEM: {problem}")
            print(f"  {'OK' if not result.problems else 'FAILED'}")
            failed += bool(result.problems)
    finally:
        await conn.close()
    return 1 if failed else 0
