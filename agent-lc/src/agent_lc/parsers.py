"""Response parsers: what the backend needs from a provider's raw response, nothing more.

LangChain makes every model call. The raw response it received is stored as it came, and
these parsers read from it what the backend needs while the turn runs:
- tokens (for the cost and the spend cap) and the returned model id;
- the finish reason (normalised, and the provider's own value);
- the tool calls with their call ids (to match LangChain's tool node calls to the model's);
- the reply text (for the ``agent_message`` event and the API answer).
Reasoning is not extracted: it stays in the stored raw response, which the experiment layer
reads. The reading rules were first copied from the harness adapters (harness/src/harness/
plugins/adapters at 68cdd32, now in git history), so call ids, tokens and finish reasons are
recorded the same way as before.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from agent_lc.common.canonical import sha256_json
from agent_lc.common.registry import AdapterKind, ModelEntry
from agent_lc.common.schemas.events import TokenUsage
from agent_lc.common.schemas.messages import ToolCallPart


class StopReason(StrEnum):
    """Why a call stopped, as the parsers read it."""

    END_TURN = "end_turn"
    TOOL_CALLS = "tool_calls"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    OTHER = "other"


@dataclass(frozen=True)
class Parsed:
    """What the backend reads from one raw response."""

    text: str
    tool_calls: tuple[ToolCallPart, ...]
    stop_reason: StopReason
    provider_stop_reason: str | None
    tokens: TokenUsage
    returned_model_id: str | None


Parser = Callable[[dict[str, Any]], Parsed]


class MissingCredentialsError(RuntimeError):
    """The API key variable for a provider is not set (its value is never shown)."""


def key_variable(entry: ModelEntry) -> str:
    """Name of the environment variable holding the provider's API key."""
    if entry.api_key_env:
        return entry.api_key_env
    return f"{entry.provider.upper().replace('-', '_')}_API_KEY"


def json_arguments(text: str | None) -> dict[str, Any]:
    """Parse tool-call arguments; keep invalid JSON as ``{"_raw": text}``."""
    if not text:
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return {"_raw": text}
    return value if isinstance(value, dict) else {"_raw": text}


def _joined(texts: list[str]) -> str:
    return "\n".join(texts)


# Chat Completions (Sarvam and other OpenAI-compatible servers).
_CHAT_STOPS: Final = {
    "stop": StopReason.END_TURN,
    "tool_calls": StopReason.TOOL_CALLS,
    "length": StopReason.MAX_TOKENS,
    "content_filter": StopReason.REFUSAL,
}


def parse_chat(body: dict[str, Any]) -> Parsed:
    """Chat Completions response (``reasoning_content`` stays in the raw body)."""
    choice = (body.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    content = message.get("content")
    texts = [content] if isinstance(content, str) and content else []
    calls = tuple(
        ToolCallPart(
            call_id=call["id"],
            tool_name=(call.get("function") or {}).get("name", ""),
            arguments=json_arguments((call.get("function") or {}).get("arguments")),
        )
        for call in message.get("tool_calls") or []
    )
    finish = choice.get("finish_reason")
    stop = _CHAT_STOPS.get(finish or "", StopReason.OTHER)
    if stop is StopReason.END_TURN and calls:
        stop = StopReason.TOOL_CALLS
    if message.get("refusal"):
        stop = StopReason.REFUSAL
    usage = body.get("usage") or {}
    return Parsed(
        text=_joined(texts),
        tool_calls=calls,
        stop_reason=stop,
        provider_stop_reason=finish,
        tokens=TokenUsage(
            input=usage.get("prompt_tokens"),
            cached_input=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            output=usage.get("completion_tokens"),
            reasoning=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
        ),
        returned_model_id=body.get("model"),
    )


def parse_responses(body: dict[str, Any]) -> Parsed:
    """OpenAI Responses API response (reasoning summaries stay in the raw body)."""
    texts: list[str] = []
    calls: list[ToolCallPart] = []
    refused = False
    for item in body.get("output") or []:
        kind = item.get("type")
        if kind == "message":
            for content in item.get("content") or []:
                if content.get("type") == "output_text":
                    texts.append(content.get("text", ""))
                elif content.get("type") == "refusal":
                    refused = True
                    texts.append(content.get("refusal", ""))
        elif kind == "function_call":
            calls.append(
                ToolCallPart(
                    call_id=item["call_id"],
                    tool_name=item["name"],
                    arguments=json_arguments(item.get("arguments")),
                )
            )
    usage = body.get("usage") or {}
    incomplete = (body.get("incomplete_details") or {}).get("reason")
    if refused:
        stop = StopReason.REFUSAL
    elif calls:
        stop = StopReason.TOOL_CALLS
    elif incomplete == "max_output_tokens":
        stop = StopReason.MAX_TOKENS
    elif body.get("status") == "completed":
        stop = StopReason.END_TURN
    else:
        stop = StopReason.OTHER
    return Parsed(
        text=_joined(texts),
        tool_calls=tuple(calls),
        stop_reason=stop,
        provider_stop_reason=incomplete or body.get("status"),
        tokens=TokenUsage(
            input=usage.get("input_tokens"),
            cached_input=(usage.get("input_tokens_details") or {}).get("cached_tokens"),
            output=usage.get("output_tokens"),
            reasoning=(usage.get("output_tokens_details") or {}).get("reasoning_tokens"),
        ),
        returned_model_id=body.get("model"),
    )


_ANTHROPIC_STOPS: Final = {
    "end_turn": StopReason.END_TURN,
    "tool_use": StopReason.TOOL_CALLS,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
}


def parse_anthropic(body: dict[str, Any]) -> Parsed:
    """Anthropic Messages response (thinking blocks stay in the raw body)."""
    texts: list[str] = []
    calls: list[ToolCallPart] = []
    for block in body.get("content") or []:
        if block.get("type") == "text":
            texts.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            calls.append(
                ToolCallPart(
                    call_id=block["id"],
                    tool_name=block["name"],
                    arguments=block.get("input") or {},
                )
            )
    usage = body.get("usage") or {}
    cache_read = usage.get("cache_read_input_tokens") or 0
    cache_write = usage.get("cache_creation_input_tokens") or 0
    base_input = usage.get("input_tokens")
    stop = body.get("stop_reason")
    return Parsed(
        text=_joined(texts),
        tool_calls=tuple(calls),
        stop_reason=_ANTHROPIC_STOPS.get(stop or "", StopReason.OTHER),
        provider_stop_reason=stop,
        tokens=TokenUsage(
            input=None if base_input is None else base_input + cache_read + cache_write,
            cached_input=cache_read,
            output=usage.get("output_tokens"),
            reasoning=None,
        ),
        returned_model_id=body.get("model"),
    )


GENERATED: Final = "gen-"  # call ids for Gemini function calls without an id
_GOOGLE_REFUSALS: Final = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}


def parse_gemini(body: dict[str, Any]) -> Parsed:
    """Gemini generateContent response (thought parts stay in the raw body).

    A function call without an id gets ``gen-<responseId>-<index of the part>``.
    """
    candidate = (body.get("candidates") or [{}])[0]
    response_id = str(body.get("responseId") or sha256_json(body)[:12])
    texts: list[str] = []
    calls: list[ToolCallPart] = []
    for index, part in enumerate((candidate.get("content") or {}).get("parts") or []):
        if part.get("thought"):
            continue
        if "functionCall" in part:
            call = part["functionCall"]
            calls.append(
                ToolCallPart(
                    call_id=call.get("id") or f"{GENERATED}{response_id}-{index}",
                    tool_name=call["name"],
                    arguments=call.get("args") or {},
                )
            )
        elif "text" in part:
            texts.append(part["text"])
    finish = candidate.get("finishReason")
    if calls:
        stop = StopReason.TOOL_CALLS
    elif finish == "STOP":
        stop = StopReason.END_TURN
    elif finish == "MAX_TOKENS":
        stop = StopReason.MAX_TOKENS
    elif finish in _GOOGLE_REFUSALS or (body.get("promptFeedback") or {}).get("blockReason"):
        stop = StopReason.REFUSAL
    else:
        stop = StopReason.OTHER
    usage = body.get("usageMetadata") or {}
    thoughts = usage.get("thoughtsTokenCount")
    candidates = usage.get("candidatesTokenCount")
    output = (
        None if candidates is None and thoughts is None else (candidates or 0) + (thoughts or 0)
    )
    return Parsed(
        text=_joined(texts),
        tool_calls=tuple(calls),
        stop_reason=stop,
        provider_stop_reason=finish,
        tokens=TokenUsage(
            input=usage.get("promptTokenCount"),
            cached_input=usage.get("cachedContentTokenCount"),
            output=output,
            reasoning=thoughts,
        ),
        returned_model_id=body.get("modelVersion"),
    )


PARSERS: Final[dict[AdapterKind, Parser]] = {
    AdapterKind.OPENAI_COMPATIBLE: parse_chat,
    AdapterKind.OPENAI: parse_responses,
    AdapterKind.ANTHROPIC: parse_anthropic,
    AdapterKind.GOOGLE: parse_gemini,
}


def make_parser(entry: ModelEntry, env: Mapping[str, str] | None = None) -> Parser:
    """The parser for a registry entry; checks the provider's key variable is set.

    Raises:
        MissingCredentialsError: The provider's API key variable is not set.
    """
    env = os.environ if env is None else env
    variable = key_variable(entry)
    if not env.get(variable, "").strip():
        raise MissingCredentialsError(f"{variable} is not set (see agent-lc/.env.example)")
    return PARSERS[entry.adapter]
