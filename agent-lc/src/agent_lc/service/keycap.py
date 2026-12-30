# First copied on 2026-11-02 from agent/src/agent_server/keycap.py (commit 68cdd32); reads the
# model_call events since agent-contract@2 (no model_calls table). agent-lc owns this file.
"""Provider API key caps: no new turn on a key at or above its stop.

Per key label in ``api_keys``: spent = the cost of every model call recorded on the key since
its ``counts_from``, plus a reserve for the turns claimed on it now (their ``max_calls`` at
``call_reserve_usd`` each). A key is blocked while ``spent + reserve >= stop_usd``, or while
any of its calls has no price (cost unknown: never spend blindly). Cost is recorded on each
``model_call`` event, so this is one query (index ``events_model_call_key_idx``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

import psycopg

from agent_lc.service.db import sql_for

DEFAULT_CALL_RESERVE_USD: Final = 0.02

_SPEND = """
SELECT k.key_label, k.provider, k.stop_usd::float8,
    coalesce((SELECT sum((e.payload->>'cost_usd')::numeric) FROM {agent}.events e
              WHERE e.type = 'model_call' AND e.payload->>'key_label' = k.key_label
              AND e.ts >= k.counts_from), 0)::float8,
    (SELECT count(*) FROM {agent}.events e WHERE e.type = 'model_call'
     AND e.payload->>'key_label' = k.key_label AND e.ts >= k.counts_from
     AND e.payload->>'status' = 'ok' AND e.payload->>'cost_usd' IS NULL),
    coalesce((SELECT sum(j.max_calls) FROM {agent}.turn_jobs j
              WHERE j.key_label = k.key_label AND j.status = 'claimed'), 0)
FROM {agent}.api_keys k ORDER BY k.key_label"""


@dataclass(frozen=True)
class KeySpend:
    """Spend and reserve of one API key."""

    key_label: str
    provider: str
    stop_usd: float
    spent_usd: float
    unpriced_calls: int
    calls_in_flight: int

    def blocked(self, call_reserve_usd: float) -> bool:
        """True when no new turn may start on the key."""
        reserve = self.calls_in_flight * call_reserve_usd
        return self.unpriced_calls > 0 or self.spent_usd + reserve >= self.stop_usd


async def key_spends(conn: psycopg.AsyncConnection[Any], *, schema: str) -> list[KeySpend]:
    """Spend of every key with a cap."""
    cur = await conn.execute(sql_for(_SPEND, schema))
    return [
        KeySpend(str(a), str(b), float(c), float(d), int(e), int(f))
        for a, b, c, d, e, f in await cur.fetchall()
    ]


async def known_key(conn: psycopg.AsyncConnection[Any], *, schema: str, key_label: str) -> bool:
    """True when the key has an ``api_keys`` row (a cap set by the owner)."""
    cur = await conn.execute(
        sql_for("SELECT 1 FROM {agent}.api_keys WHERE key_label = %s", schema), (key_label,)
    )
    return await cur.fetchone() is not None
