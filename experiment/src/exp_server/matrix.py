"""Expand a validated experiment into runs: agent x request x repeat, in a seeded order.

A run's id is derived from the config id and its coordinates, so expanding the same
experiment twice gives the same runs. The order is a shuffle seeded by the spec's ``seed``:
agents (and backends) interleave in time, so time of day and provider load do not line up
with one of them.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass
from typing import Any

from exp_server.validate import Validation


@dataclass(frozen=True)
class PlannedRun:
    """One run before it is written to the registry."""

    run_id: str
    position: int
    agent_key: str
    request_id: str
    repeat_index: int
    user_id: str
    turns: tuple[str, ...]
    meta: dict[str, Any]


def run_id_for(config_id: str, agent_key: str, request_id: str, repeat_index: int) -> str:
    """``run-`` + 16 hex of sha256 over the run's coordinates."""
    material = f"{config_id}|{agent_key}|{request_id}|{repeat_index}".encode()
    return "run-" + hashlib.sha256(material).hexdigest()[:16]


def expand(validation: Validation) -> list[PlannedRun]:
    """The runs of a valid, online-checked experiment, in run order."""
    spec, config_id = validation.spec, validation.config_id
    if spec is None or config_id is None:
        raise ValueError("expand needs a valid experiment checked against its backends")
    cells = [
        (agent.key, request, repeat)
        for agent in spec.agents
        for request in validation.requests
        for repeat in range(spec.repeats)
    ]
    random.Random(spec.seed).shuffle(cells)
    runs = []
    for position, (agent_key, request, repeat) in enumerate(cells):
        run_id = run_id_for(config_id, agent_key, request.id, repeat)
        runs.append(
            PlannedRun(
                run_id=run_id,
                position=position,
                agent_key=agent_key,
                request_id=request.id,
                repeat_index=repeat,
                user_id=f"exp-{run_id[4:]}",
                turns=tuple(request.turns),
                meta=dict(request.meta),
            )
        )
    return runs
