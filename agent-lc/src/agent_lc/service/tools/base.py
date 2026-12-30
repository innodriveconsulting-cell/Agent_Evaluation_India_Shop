# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/tools/base.py
"""The tool interfaces of the engine (design 3.6).

``ToolSession`` is what the engine calls during one turn: the tool definitions offered and
a call. ``AgentTool`` is the plug-in point for agent-side tools (memory, ask_user_question:
backlog). Its outcome may pause the turn to wait for the user (``AwaitUser``, reserved).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from agent_lc.common.schemas.events import RawPayload
from agent_lc.common.schemas.messages import ToolCallPart, ToolDefinition, ToolResultPart
from agent_lc.service.events import RejectReason

# Stores a raw body and returns its reference (``Recorder.store_raw``).
RawStore = Callable[[RawPayload], Awaitable[str]]


@dataclass(frozen=True)
class ToolOutcome:
    """What a tool call produced: the result shown to the model, its raw body, a refusal."""

    result: ToolResultPart
    raw_ref: str | None = None
    reject_reason: RejectReason | None = None


@dataclass(frozen=True)
class AwaitUser:
    """Reserved: the tool asks the user a question; the turn ends ``awaiting_user``."""

    question: str
    call_id: str


@runtime_checkable
class ToolSession(Protocol):
    """The tools of one turn of one session."""

    @property
    def definitions(self) -> tuple[ToolDefinition, ...]:
        """The tools offered to the model, in order."""
        ...

    async def call(self, call: ToolCallPart, store_raw: RawStore) -> ToolOutcome:
        """Run one call. Tool failures are results; raise only when the tool layer is broken."""
        ...


@runtime_checkable
class AgentTool(Protocol):
    """An agent-side tool (none exist yet)."""

    @property
    def source(self) -> Literal["agent"]:
        """Always ``agent``."""
        ...

    def definition(self) -> ToolDefinition:
        """The tool definition."""
        ...

    async def call(self, call: ToolCallPart, store_raw: RawStore) -> ToolOutcome | AwaitUser:
        """Run one call."""
        ...
