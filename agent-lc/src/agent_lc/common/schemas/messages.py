# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# harness/src/harness/schemas/messages.py
"""Canonical, provider-neutral messages.

Every message in a session is stored in this form. Adapters translate it to a provider's
format and back. The core never sees a provider format.

Rules:
- A message is an actor plus an ordered list of parts. Part order is significant and is
  kept exactly, so an adapter can put reasoning next to the tool call it belongs to.
- JSON round-trips are lossless: ``Message.model_validate_json(m.model_dump_json()) == m``.
- Models are frozen and reject unknown fields.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

NonEmptyStr = Annotated[str, Field(min_length=1)]

# Adapter names; equal to common.registry.AdapterKind values (a test checks this).
# A ReasoningPart blob_type always starts with one of them.
ADAPTER_NAMES: Final = ("anthropic", "openai", "google", "openai_compatible")


class Frozen(BaseModel):
    """Base for this backend's models: immutable, unknown fields rejected."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Actor(StrEnum):
    """Who produced a message or an event."""

    USER = "user"
    AGENT = "agent"
    TOOL = "tool"
    ENVIRONMENT = "environment"
    SYSTEM = "system"


class TextPart(Frozen):
    """Plain text."""

    type: Literal["text"] = "text"
    text: str


class ToolCallPart(Frozen):
    """A tool call requested by the agent.

    Attributes:
        call_id: The provider's call id, or one the adapter made if the provider has none.
            It must be unique within the session; the matching result uses the same id.
        tool_name: Tool name exactly as the environment exposes it.
        arguments: Parsed JSON arguments. If the provider sent arguments that are not valid
            JSON, the adapter keeps the raw string under the single key ``"_raw"``.
    """

    type: Literal["tool_call"] = "tool_call"
    call_id: NonEmptyStr
    tool_name: NonEmptyStr
    arguments: dict[str, JsonValue]


class ToolResultPart(Frozen):
    """The result of a tool call, as given back to the agent.

    Attributes:
        call_id: The id of the ToolCallPart this answers.
        content: The result content exactly as passed to the model (text or JSON).
        is_error: True when the tool failed; content then holds the error shown to the model.
    """

    type: Literal["tool_result"] = "tool_result"
    call_id: NonEmptyStr
    content: JsonValue
    is_error: bool = False


class ReasoningPart(Frozen):
    """Model reasoning: a readable summary and/or an opaque provider blob.

    Some providers require their reasoning state to be sent back on the next call
    (for example Claude thinking signatures, OpenAI encrypted reasoning items and Gemini
    thought signatures). Adapters must store that state here unchanged and send it back
    unchanged; only the adapter for ``provider`` may interpret ``blob``.

    Attributes:
        provider: Provider that produced the reasoning, for example ``"anthropic"``.
        summary: Readable reasoning text exactly as returned, or None if none was returned.
        blob: Opaque state as text (binary data base64-encoded), or None.
        blob_type: What the blob is, as ``<adapter>.<kind>``. The prefix always equals
            the adapter name (``anthropic``, ``openai``, ``google`` or
            ``openai_compatible``), for example ``"anthropic.signature"``,
            ``"anthropic.redacted_thinking"``, ``"openai.encrypted_content"`` or
            ``"google.thought_signature"``. Required exactly when ``blob`` is set.
    """

    type: Literal["reasoning"] = "reasoning"
    provider: NonEmptyStr
    summary: str | None = None
    blob: str | None = None
    blob_type: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.blob is None) != (self.blob_type is None):
            raise ValueError("blob and blob_type must both be set or both be null")
        if self.blob_type is not None:
            prefix, dot, kind = self.blob_type.partition(".")
            if prefix not in ADAPTER_NAMES or not dot or not kind:
                raise ValueError(
                    f"blob_type {self.blob_type!r} must be '<adapter>.<kind>' with adapter one "
                    f"of {', '.join(ADAPTER_NAMES)}"
                )
        if self.summary is None and self.blob is None:
            raise ValueError("a reasoning part needs a summary, a blob, or both")
        return self


Part = Annotated[
    TextPart | ToolCallPart | ToolResultPart | ReasoningPart, Field(discriminator="type")
]


class Message(Frozen):
    """One message in a session.

    Attributes:
        actor: Who produced it.
        parts: Ordered content. Agent messages may hold text, tool calls and reasoning;
            tool messages hold tool results; other actors hold text.
    """

    actor: Actor
    parts: tuple[Part, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_parts(self) -> Self:
        allowed: dict[Actor, tuple[str, ...]] = {
            Actor.AGENT: ("text", "tool_call", "reasoning"),
            Actor.TOOL: ("tool_result",),
        }
        kinds = allowed.get(self.actor, ("text",))
        for part in self.parts:
            if part.type not in kinds:
                raise ValueError(f"{self.actor.value} messages cannot hold {part.type} parts")
        return self

    @property
    def text(self) -> str:
        """All text parts joined with newlines (empty when there are none)."""
        return "\n".join(p.text for p in self.parts if isinstance(p, TextPart))

    @property
    def tool_calls(self) -> tuple[ToolCallPart, ...]:
        """The tool call parts, in order."""
        return tuple(p for p in self.parts if isinstance(p, ToolCallPart))


class ToolDefinition(Frozen):
    """A tool offered to the agent, in neutral form. Adapters translate it per provider.

    Attributes:
        name: Tool name exactly as the environment exposes it.
        description: Description shown to the model, unchanged from the environment.
        input_schema: JSON Schema of the arguments, unchanged from the environment.
    """

    name: NonEmptyStr
    description: str
    input_schema: dict[str, JsonValue]


def user_text(text: str) -> Message:
    """Build a user message with one text part."""
    return Message(actor=Actor.USER, parts=(TextPart(text=text),))
