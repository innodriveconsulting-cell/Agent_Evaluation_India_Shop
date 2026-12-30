# First copied on 2026-11-02 from agent/src/agent_server/events.py (commit 68cdd32); slimmed
# for agent-contract@2 the same day. agent-lc owns this file.
"""Events of agent-contract@2: the ordered trajectory of a session, recorded once.

A session is an ordered stream of events, one per step: the user's message, each model call,
each tool call and its result, the reply, the end of the turn. Each event holds only what is
not in a raw body (who, when, which call, status, tokens and cost for the spend cap); the
content itself (what the model received, its reasoning, its tool calls and the tool results)
is the raw body the event points to (``raw_ref``, and for a model call both raw references).
Nothing derived from a raw body is stored twice; the experiment layer reads the raw bodies.
``contract/agent-contract@2/events.schema.json`` is generated from these models.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal, Self

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from agent_lc.common.schemas.events import TokenUsage
from agent_lc.common.schemas.messages import Frozen, Message, NonEmptyStr
from agent_lc.service.ids import SESSION_ID_RE


class EventType(StrEnum):
    """Kinds of event, in their usual order within a turn."""

    SESSION_CREATED = "session_created"
    USER_MESSAGE = "user_message"
    MODEL_CALL = "model_call"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    AGENT_MESSAGE = "agent_message"
    ERROR = "error"
    INVOCATION_END = "invocation_end"


class Author(StrEnum):
    """Who produced an event."""

    USER = "user"
    AGENT = "agent"
    TOOL = "tool"
    SYSTEM = "system"


class InvocationStatus(StrEnum):
    """What ended a turn. The agent layer has no notion of recommendation or success."""

    COMPLETED = "completed"  # the model answered without tool calls
    OUTPUT_LIMIT = "output_limit"  # the last call stopped at the output token cap
    STEP_LIMIT = "step_limit"  # the per-turn model call ceiling (a cost guard)
    CONTEXT_OVERFLOW = "context_overflow"  # the provider refused the context as too long
    BUDGET_BLOCKED = "budget_blocked"  # the API key is at its stop; the turn did not start
    INFRA_ERROR = "infra_error"
    ERROR = "error"

    @property
    def failed(self) -> bool:
        """True for failed turns (something outside the agent broke)."""
        return self in (InvocationStatus.INFRA_ERROR, InvocationStatus.ERROR)

    @property
    def retryable(self) -> bool:
        """True only for infrastructure failures; the caller decides whether to resend."""
        return self is InvocationStatus.INFRA_ERROR


class FinishReason(StrEnum):
    """Why a model call stopped, normalised across providers (the verbatim value is kept)."""

    END_TURN = "end_turn"
    TOOL_CALLS = "tool_calls"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    CONTENT_FILTER = "content_filter"
    OTHER = "other"


ToolSource = Literal["mcp", "agent"]
RejectReason = Literal["unknown_tool", "unparseable_arguments", "invalid_arguments"]


class SessionCreatedPayload(Frozen):
    """seq 0 of every session: who, which app, and the versions it runs on."""

    caller_id: NonEmptyStr
    app: NonEmptyStr
    user_id: NonEmptyStr
    profile_hash: NonEmptyStr
    manifest: dict[str, JsonValue]


class UserMessagePayload(Frozen):
    """The user's message that opens a turn."""

    message: Message
    run_options: dict[str, JsonValue] = Field(default_factory=dict)


class ModelCallPayload(Frozen):
    """One model call: its raw request and response, and what the spend cap needs.

    What the model received, its reasoning, its text and its tool calls are in the raw bodies
    (``raw_request_ref``, ``raw_response_ref``), exactly as sent and answered.
    """

    provider: NonEmptyStr
    requested_model_id: NonEmptyStr
    returned_model_id: str | None = None
    key_label: str | None = None
    status: Literal["ok", "error"]
    error_class: str | None = None
    http_status: int | None = None
    tokens: TokenUsage = Field(default_factory=TokenUsage)
    cost_usd: float | None = None
    price_table_sha256: str | None = None
    latency_ms: float = Field(ge=0)
    finish_reason: FinishReason | None = None
    provider_finish_reason: str | None = None
    tool_calls: int = Field(default=0, ge=0)
    raw_request_ref: str
    raw_response_ref: str


class ToolCallPayload(Frozen):
    """One tool call the model asked for, with its arguments as the model sent them."""

    call_id: NonEmptyStr
    tool_name: NonEmptyStr
    arguments: dict[str, JsonValue]
    source: ToolSource


class ToolResultPayload(Frozen):
    """The result of one tool call (every call has one, refused calls included).

    The result body is the event's ``raw_ref`` (the tool server's answer, unchanged).
    """

    call_id: NonEmptyStr
    is_error: bool
    reject_reason: RejectReason | None = None
    latency_ms: float | None = None


class AgentMessagePayload(Frozen):
    """The agent's reply that ends the turn (text parts of the last answer; may be empty)."""

    text: str


ErrorKind = Literal["model_call", "tool", "engine", "worker", "budget", "environment"]


class ErrorPayload(Frozen):
    """An error during a turn: where, whether it was an infrastructure failure, what."""

    kind: ErrorKind
    infrastructure: bool
    error_class: NonEmptyStr
    message: str
    turn_no: int = Field(ge=0)
    step_no: int = Field(ge=0)


class InvocationEndPayload(Frozen):
    """Last event of every turn, also on failure: status and the turn's totals."""

    status: InvocationStatus
    reason: str | None = None
    last_finish_reason: FinishReason | None = None
    steps: int = Field(ge=0)
    tool_calls: int = Field(default=0, ge=0)
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None


PAYLOADS: Final[dict[EventType, type[Frozen]]] = {
    EventType.SESSION_CREATED: SessionCreatedPayload,
    EventType.USER_MESSAGE: UserMessagePayload,
    EventType.MODEL_CALL: ModelCallPayload,
    EventType.TOOL_CALL: ToolCallPayload,
    EventType.TOOL_RESULT: ToolResultPayload,
    EventType.AGENT_MESSAGE: AgentMessagePayload,
    EventType.ERROR: ErrorPayload,
    EventType.INVOCATION_END: InvocationEndPayload,
}


class AgentEvent(Frozen):
    """One recorded event (the contract's event envelope)."""

    session_id: NonEmptyStr
    seq: int = Field(ge=0)
    event_id: NonEmptyStr
    invocation_id: str | None = None
    turn_no: int = Field(ge=0)
    step_no: int = Field(ge=0)
    author: Author
    type: EventType
    ts: AwareDatetime
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    raw_ref: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not SESSION_ID_RE.match(self.session_id):
            raise ValueError(f"malformed session_id {self.session_id!r}")
        if self.event_id != f"{self.session_id}:{self.seq:06d}":
            raise ValueError(f"event_id {self.event_id!r} does not match session and seq")
        if self.type is not EventType.SESSION_CREATED and self.invocation_id is None:
            raise ValueError(f"{self.type.value} events belong to an invocation")
        PAYLOADS[self.type].model_validate(self.payload)
        return self

    def typed(self) -> Frozen:
        """The payload as its model."""
        return PAYLOADS[self.type].model_validate(self.payload)


def normalise_finish(stop_reason: str, provider_reason: str | None) -> FinishReason:
    """The normalised finish reason from the parser's stop reason and the provider's value.

    The parsers map to end_turn, tool_calls, max_tokens, refusal or other; content filters
    are recognised from the provider's own value, which is kept verbatim besides.
    """
    raw = (provider_reason or "").lower()
    if any(k in raw for k in ("content_filter", "safety", "prohibited", "blocklist")):
        return FinishReason.CONTENT_FILTER
    try:
        return FinishReason(stop_reason)
    except ValueError:
        return FinishReason.OTHER
