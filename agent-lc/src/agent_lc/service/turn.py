"""How a turn ended (the engine's result, returned to the worker and the API)."""

from __future__ import annotations

from dataclasses import dataclass

from agent_lc.service.events import FinishReason, InvocationStatus


@dataclass(frozen=True)
class TurnResult:
    """How a turn ended."""

    status: InvocationStatus
    reason: str | None
    last_finish_reason: FinishReason | None
    reply: str
    steps: int
