"""One turn with LangChain's agent (a LangGraph graph), recorded as an agent-contract@2 trajectory.

The loop is LangChain's own: ``langchain.agents.create_agent`` with the profile's LangChain
model class at the profile's values, the profile's system prompt, and
``ModelCallLimitMiddleware`` for the one limit: a per-turn model call ceiling (a cost guard;
``run_options.max_model_calls`` may lower it). Everything else is LangChain's default: its
retries, its tool node, its message history and its context handling (no context guard). One
addition: with ``reasoning_replay`` an open model's ``reasoning_content`` goes back with its
answer (``ReasoningChatOpenAI``), as LangChain's Anthropic and Gemini classes do already.

Recording (each item once, in order):
- model calls: an HTTP transport inside the LangChain class's client stores every raw request
  and response before LangChain sees it. A ``model_call`` event points to both and holds what
  the spend cap needs (tokens and cost, read from the raw response by the response parser);
  the model's reasoning, text and tool calls stay in the raw response;
- tools: this backend's MCP session (``X-Session-Id``, raw results) wrapped as LangChain
  tools; a ``tool_call`` event holds the call as the model sent it, a ``tool_result`` event
  points to the tool server's raw answer;
- ``agent_message`` holds the reply; ``invocation_end`` the turn's status and totals.
Conversation state is LangGraph's own, as in a real deployment: an ``AsyncPostgresSaver``
checkpointer in this backend's schema, thread id = session id, each turn passing only the new
user message. What LangGraph sends back between turns shows in the raw requests.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import UTC, datetime
from functools import cached_property
from typing import Any, Final

import anthropic
import httpx
import httpx2
import psycopg
from google.genai import types as genai_types
from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatResult
from langchain_core.tools import BaseTool
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from pydantic import Field

from agent_lc.common.canonical import dumps
from agent_lc.common.prices import PriceTable
from agent_lc.common.registry import AdapterKind
from agent_lc.common.retry import INFRASTRUCTURE_CLASSES, infrastructure_class
from agent_lc.common.schemas.events import RawPayload
from agent_lc.common.schemas.messages import ToolCallPart, ToolDefinition, ToolResultPart
from agent_lc.parsers import Parser
from agent_lc.service.db import URL_ENV
from agent_lc.service.events import (
    AgentMessagePayload,
    Author,
    ErrorKind,
    ErrorPayload,
    EventType,
    FinishReason,
    InvocationEndPayload,
    InvocationStatus,
    ModelCallPayload,
    ToolCallPayload,
    ToolResultPayload,
    UserMessagePayload,
    normalise_finish,
)
from agent_lc.service.facts import ModelFacts
from agent_lc.service.profiles import LoadedProfile
from agent_lc.service.queue import JobRow
from agent_lc.service.recorder import Recorder
from agent_lc.service.scaffold import NeutralToolLoop
from agent_lc.service.tools.base import ToolSession
from agent_lc.service.turn import TurnResult

# The checkpointer sets its search_path as a connection option, which Neon's pooler does not
# pass on; on Neon this names the direct (non-pooler) endpoint. Unset: AGENT_DATABASE_URL.
CHECKPOINTER_URL_ENV = "AGENT_CHECKPOINTER_DATABASE_URL"
JSON = "application/json"
# Settings that only make a closed model's reasoning visible in its responses (they never
# change how much it reasons, and never put reasoning into a request). OpenAI returns no
# summary unless asked; Anthropic 5.5 returns empty
# thinking text unless the display is "summarized" (adaptive thinking is already its
# default); Gemini returns thought summaries only with include_thoughts.
VISIBILITY: dict[AdapterKind, dict[str, Any]] = {
    AdapterKind.OPENAI: {"reasoning": {"summary": "auto"}},
    AdapterKind.ANTHROPIC: {"thinking": {"type": "adaptive", "display": "summarized"}},
    AdapterKind.GOOGLE: {"include_thoughts": True},
}


class JsonSchemaChatGoogle(ChatGoogleGenerativeAI):
    """``ChatGoogleGenerativeAI`` that hands Gemini each MCP tool's served schema unchanged.

    The profile variant ``tool_schema: json_schema`` (docs/agent_closed_check_3a.md, section
    5). LangChain's own conversion turns ``allOf`` properties into strings and marks every
    nested field required; here, where LangChain formats the request's tools, each MCP tool's
    declaration is replaced by one carrying the served schema as ``parametersJsonSchema``.
    Everything else (the loop, the rest of the request, the parsing of the reply) stays
    LangChain's.
    """

    served_tools: dict[str, ToolDefinition] = Field(default_factory=dict)

    def bind_tools(self, tools: Any, *args: Any, **kwargs: Any) -> Any:
        """Note the served definitions of the MCP tools, then bind as LangChain does."""
        for tool in tools:
            if isinstance(tool, McpTool):
                self.served_tools[tool.definition.name] = tool.definition
        return super().bind_tools(tools, *args, **kwargs)

    def _format_tools(self, tools: Any = None, functions: Any = None) -> list[Any] | None:
        formatted = super()._format_tools(tools, functions)
        for tool in formatted or []:
            if isinstance(tool, genai_types.Tool) and tool.function_declarations:
                tool.function_declarations = [self._served(d) for d in tool.function_declarations]
        return formatted

    def _served(self, declaration: genai_types.FunctionDeclaration) -> Any:
        served = self.served_tools.get(declaration.name or "")
        if served is None:
            return declaration
        return genai_types.FunctionDeclaration(
            name=served.name,
            description=served.description,
            parameters_json_schema=served.input_schema,
        )


# Where OpenAI-compatible servers put a model's reasoning in a Chat Completions message:
# ``reasoning_content`` (Sarvam: GLM, DeepSeek, Kimi, Sarvam 105B), ``reasoning`` (newer vLLM).
REASONING_FIELDS: Final = ("reasoning_content", "reasoning")


class ReasoningChatOpenAI(ChatOpenAI):
    """``ChatOpenAI`` that sends each answer's reasoning back with that answer.

    LangChain's ``ChatOpenAI`` targets the official OpenAI API and drops non-standard fields
    such as ``reasoning_content`` (its documented scope), while its Anthropic and Gemini
    classes keep their providers' reasoning in the conversation. For a profile with
    ``reasoning_replay: true`` this class keeps the field on the ``AIMessage``
    (``additional_kwargs``, so LangGraph's checkpointer stores it) and writes it back onto
    that assistant message in later requests. Everything else is ChatOpenAI's.
    """

    def _create_chat_result(
        self, response: Any, generation_info: dict[str, Any] | None = None
    ) -> ChatResult:
        result = super()._create_chat_result(response, generation_info)
        body = response if isinstance(response, dict) else response.model_dump(warnings=False)
        for generation, choice in zip(result.generations, body.get("choices") or [], strict=False):
            message = choice.get("message") or {}
            for name in REASONING_FIELDS:
                if message.get(name):
                    generation.message.additional_kwargs[name] = message[name]
                    break
        return result

    def _get_request_payload(
        self, input_: Any, *, stop: list[str] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        payload: dict[str, Any] = super()._get_request_payload(input_, stop=stop, **kwargs)
        messages = self._convert_input(input_).to_messages()
        for message, sent in zip(messages, payload.get("messages") or [], strict=False):
            if isinstance(message, AIMessage) and sent.get("role") == "assistant":
                for name in REASONING_FIELDS:
                    if name in message.additional_kwargs:
                        sent[name] = message.additional_kwargs[name]
        return payload


class RecordingChatAnthropic(ChatAnthropic):
    """``ChatAnthropic`` whose async client sends through the recording transport.

    Only the HTTP client changes (``ChatAnthropic`` accepts none as a parameter); the
    requests are the ones LangChain builds.
    """

    recording_client: Any = None

    @cached_property
    def _async_client(self) -> anthropic.AsyncClient:
        return anthropic.AsyncClient(**self._client_params, http_client=self.recording_client)


def error_class_for_status(status: int, text: str) -> str:
    """A short error class for a failed HTTP answer (``retry.INFRASTRUCTURE_CLASSES`` names)."""
    lowered = text.lower()
    if status in (400, 413) and any(
        k in lowered for k in ("context", "too long", "too many tokens", "maximum", "exceeds")
    ):
        return "context_overflow"
    if status == 429:
        return "rate_limit"
    if status in (401, 403):
        return "auth"
    if status >= 500:
        return "server_error"
    return "bad_request"


class McpTool(BaseTool):
    """One served MCP tool as a LangChain tool; the call runs through this backend's session."""

    engine: Any
    definition: ToolDefinition

    def _run(self, *args: Any, **kwargs: Any) -> str:
        raise NotImplementedError("async only")

    async def _arun(self, *args: Any, **kwargs: Any) -> str:
        kwargs.pop("run_manager", None)
        kwargs.pop("config", None)
        return str(await self.engine.run_tool(self.definition.name, kwargs))


class RecordingTransport(httpx.AsyncBaseTransport):
    """Stores each raw model request and response, then hands the response to LangChain."""

    def __init__(self, engine: LangGraphEngine, inner: httpx.AsyncClient) -> None:
        self.engine = engine
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Send the request, record both raw bodies, return the response unchanged."""
        body = request.content.decode("utf-8")
        started = time.monotonic()
        response = await self.inner.send(request)
        content = await response.aread()
        latency_ms = (time.monotonic() - started) * 1000
        await self.engine.on_model_http(body, response.status_code, content, latency_ms)
        headers = [
            (k, v)
            for k, v in response.headers.multi_items()
            if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        ]
        return httpx.Response(response.status_code, headers=headers, content=content)


class RecordingTransport2(httpx2.AsyncBaseTransport):
    """The same recording, for SDKs built on ``httpx2`` (the Anthropic SDK)."""

    def __init__(self, engine: LangGraphEngine) -> None:
        self.engine = engine
        self.inner = httpx2.AsyncClient(timeout=600)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Send the request, record both raw bodies, return the response unchanged."""
        body = request.content.decode("utf-8")
        started = time.monotonic()
        response = await self.inner.send(request)
        content = await response.aread()
        latency_ms = (time.monotonic() - started) * 1000
        await self.engine.on_model_http(body, response.status_code, content, latency_ms)
        headers = [
            (k, v)
            for k, v in response.headers.multi_items()
            if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        ]
        return httpx2.Response(response.status_code, headers=headers, content=content)


class LangGraphEngine:
    """Runs one turn with LangChain's agent and records its trajectory."""

    def __init__(
        self,
        *,
        parser: Parser,
        tools: ToolSession,
        recorder: Recorder,
        loaded: LoadedProfile,
        facts: ModelFacts,
        prices: PriceTable,
        price_table_sha256: str,
        scaffold: NeutralToolLoop,
        key_label: str | None,
        http_client: httpx.AsyncClient | None = None,
        checkpointer_url: str | None = None,
    ) -> None:
        self.parser = parser
        self.tools = tools
        self.rec = recorder
        self.loaded = loaded
        self.profile = loaded.profile
        self.facts = facts
        self.prices = prices
        self.price_table_sha256 = price_table_sha256
        self.scaffold = scaffold
        self.key_label = key_label
        self._http = http_client
        self._checkpointer_url = checkpointer_url
        self._lock = asyncio.Lock()
        self._tool_lock = asyncio.Lock()  # LangChain's tool node runs calls concurrently
        self._inv = ""
        self._turn = 0
        self._steps = 0
        self._last_finish: FinishReason | None = None
        self._last_had_calls = False
        self._last_error: str | None = None
        self._pending: list[ToolCallPart] = []
        self._tokens = {"input": 0, "output": 0, "reasoning": 0}
        self._cost: float | None = 0.0
        self._tool_calls = 0
        self._reply = ""

    async def emit(
        self, kind: EventType, payload: Any, step: int, author: Author, raw: str | None = None
    ) -> None:
        """Record an event of the current turn."""
        async with self._lock:
            await self.rec.emit(
                kind,
                payload,
                invocation_id=self._inv,
                turn=self._turn,
                step=step,
                author=author,
                raw=raw,
            )

    async def store_raw(self, payload: RawPayload) -> str:
        """Store a raw body (serialised with the event writes on the one connection)."""
        async with self._lock:
            return await self.rec.store_raw(payload)

    def _limit(self, job: JobRow) -> int:
        """The turn's model call ceiling: the profile's, lowered by ``max_model_calls``."""
        bounds = [self.profile.runaway_ceiling_per_turn]
        option = job.run_options.get("max_model_calls")
        if isinstance(option, int):
            bounds.append(option)
        return min(bounds)

    def chat_model(self) -> BaseChatModel:
        """The LangChain class for the profile's provider, with the profile's values only.

        Open models: ``ChatOpenAI`` on Chat Completions with the policy's sampling. Closed
        models: the provider's own LangChain class with the output budget and the visibility
        setting (``VISIBILITY``) only; sampling and effort stay at the provider's defaults.
        Every other setting is LangChain's default.
        """
        entry = self.loaded.entry
        params = self.profile.params
        extra = dict(params.extra)
        wanted = params.max_output_tokens
        cap = entry.max_output_tokens
        budget = min(wanted, cap) if wanted and cap else wanted
        inner = self._http or httpx.AsyncClient(timeout=600)
        transport = RecordingTransport(self, inner)
        key = os.environ.get(self.key_label or "", "") or "unused"
        kind = entry.adapter
        if kind is AdapterKind.OPENAI_COMPATIBLE:
            top_p = extra.pop("top_p", None)
            chat_class = ReasoningChatOpenAI if self.profile.reasoning_replay else ChatOpenAI
            return chat_class(
                model=entry.api_model_id,
                base_url=entry.base_url,
                api_key=key,
                temperature=params.temperature,
                top_p=top_p,
                max_tokens=budget,
                model_kwargs=extra,
                http_async_client=httpx.AsyncClient(transport=transport, timeout=600),
                use_responses_api=False,
                disable_streaming=True,
                http_socket_options=(),  # only for LangChain's own (unused) sync client
            )
        if kind is AdapterKind.OPENAI:
            return ChatOpenAI(
                model=entry.api_model_id,
                base_url=entry.base_url,
                api_key=key,
                max_tokens=budget,
                http_async_client=httpx.AsyncClient(transport=transport, timeout=600),
                use_responses_api=True,
                disable_streaming=True,
                http_socket_options=(),
                **VISIBILITY[kind],
            )
        if kind is AdapterKind.ANTHROPIC:
            url = entry.base_url or "https://api.anthropic.com"
            return RecordingChatAnthropic(
                model=entry.api_model_id,
                api_key=key,
                base_url=url,
                max_tokens=budget,
                streaming=False,
                recording_client=httpx2.AsyncClient(
                    transport=RecordingTransport2(self), base_url=url, timeout=600
                ),
                **VISIBILITY[kind],
            )
        if kind is AdapterKind.GOOGLE:
            optional = {"base_url": entry.base_url} if entry.base_url else {}
            google_class = (
                JsonSchemaChatGoogle
                if self.profile.tool_schema == "json_schema"
                else ChatGoogleGenerativeAI
            )
            return google_class(
                model=entry.api_model_id,
                google_api_key=key,
                max_output_tokens=budget,
                client_args={"transport": transport},
                disable_streaming=True,
                **optional,
                **VISIBILITY[kind],
            )
        raise ValueError(f"{self.profile.ref}: no LangChain class for adapter {kind.value}")

    async def run(self, job: JobRow) -> TurnResult:
        """Run the turn of ``job`` (LangGraph's checkpointer holds the earlier turns)."""
        self._inv, self._turn = job.invocation_id, job.turn_no
        options = UserMessagePayload(message=job.message, run_options=job.run_options)
        await self.emit(EventType.USER_MESSAGE, options, 0, Author.USER)
        limit = self._limit(job)
        try:
            status, reason = await self._loop(job, limit)
        except Exception as exc:  # noqa: BLE001 (any failure ends the turn, never the worker)
            status, reason = await self._failed(exc)
        closing = InvocationEndPayload(
            status=status,
            reason=reason,
            last_finish_reason=self._last_finish,
            steps=self._steps,
            tool_calls=self._tool_calls,
            input_tokens=self._tokens["input"],
            output_tokens=self._tokens["output"],
            reasoning_tokens=self._tokens["reasoning"],
            cost_usd=self._cost,
        )
        await self.emit(EventType.INVOCATION_END, closing, 0, Author.SYSTEM)
        return TurnResult(status, reason, self._last_finish, self._reply, self._steps)

    async def _failed(self, exc: Exception) -> tuple[InvocationStatus, str]:
        """How a turn that raised ends, the same way for every provider's SDK.

        A failed model answer was already classed by the recording transport
        (``error_class_for_status``); a failure without an answer (connection, timeout) is
        classed from the exception; anything else is an error of this backend.
        """
        error_class = self._last_error
        if error_class is None:
            error_class = infrastructure_class(exc)
            if error_class is None:
                await self._error("engine", False, "engine_error", type(exc).__name__)
                return InvocationStatus.ERROR, f"engine: {type(exc).__name__}"
            await self._error("model_call", True, error_class, type(exc).__name__)
            return InvocationStatus.INFRA_ERROR, f"model call: {error_class}"
        infra = error_class in INFRASTRUCTURE_CLASSES
        await self._error("model_call", infra, error_class, "the model call failed")
        if error_class == "context_overflow":
            return InvocationStatus.CONTEXT_OVERFLOW, "the provider refused the context"
        if infra:
            return InvocationStatus.INFRA_ERROR, f"model call: {error_class}"
        return InvocationStatus.ERROR, f"model call: {error_class}"

    async def _checkpointer_conn(self) -> psycopg.AsyncConnection[Any]:
        """A connection for LangGraph's checkpointer, its tables in this backend's schema."""
        url = (
            self._checkpointer_url
            or os.environ.get(CHECKPOINTER_URL_ENV, "").strip()
            or os.environ[URL_ENV]
        )
        return await psycopg.AsyncConnection.connect(
            url,
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,
            options=f"-c search_path={self.rec.schema}",
        )

    async def _loop(self, job: JobRow, limit: int) -> tuple[InvocationStatus, str | None]:
        tools = [
            McpTool(
                name=d.name,
                description=d.description,
                args_schema=d.input_schema,
                engine=self,
                definition=d,
            )
            for d in self.tools.definitions
        ]
        async with await self._checkpointer_conn() as conn:
            agent = create_agent(
                self.chat_model(),
                tools=tools,
                system_prompt=self.scaffold.system_prompt,
                middleware=[ModelCallLimitMiddleware(run_limit=limit, exit_behavior="end")],
                checkpointer=AsyncPostgresSaver(conn),
            )
            await agent.ainvoke(
                {"messages": [HumanMessage(content=job.message.text)]},
                config={
                    "configurable": {"thread_id": self.rec.session_id},
                    # LangGraph counts supersteps (model, tools and middleware nodes), several
                    # per model call; the call-limit middleware must be what ends a turn.
                    "recursion_limit": 10 * limit + 25,
                },
            )
        if not self._last_had_calls and self._steps > 0:
            if self._last_finish is FinishReason.MAX_TOKENS:
                return InvocationStatus.OUTPUT_LIMIT, "the answer stopped at the output cap"
            return InvocationStatus.COMPLETED, None
        return InvocationStatus.STEP_LIMIT, f"step_limit reached after {self._steps} steps"

    async def on_model_http(
        self, body: str, status: int, content: bytes, latency_ms: float
    ) -> None:
        """Record one model HTTP exchange (called by the transport, before LangChain parses).

        Both raw bodies are stored first; the ``model_call`` event points to them and holds
        only what the spend cap and the trajectory need. The response parser reads the tokens,
        finish reason, tool calls (for their call ids) and reply text from the raw response.
        """
        provider = self.profile.provider
        request_ref = await self.store_raw(
            RawPayload(source=provider, content_type=JSON, body=body)
        )
        text = content.decode("utf-8", errors="replace")
        response_ref = await self.store_raw(
            RawPayload(source=provider, content_type=JSON, body=text)
        )
        step = self._steps + 1
        common: dict[str, Any] = {
            "provider": provider,
            "requested_model_id": self.profile.model,
            "key_label": self.key_label,
            "price_table_sha256": self.price_table_sha256,
            "latency_ms": latency_ms,
            "http_status": status,
            "raw_request_ref": request_ref,
            "raw_response_ref": response_ref,
        }
        if status != 200:
            self._last_error = error_class_for_status(status, text)
            failed = ModelCallPayload(status="error", error_class=self._last_error, **common)
            await self.emit(EventType.MODEL_CALL, failed, step, Author.AGENT, response_ref)
            return
        self._last_error = None  # an SDK retry succeeded: an earlier failed try is not the cause
        self._steps = step
        parsed = self.parser(json.loads(text))
        tokens = parsed.tokens
        finish = normalise_finish(parsed.stop_reason.value, parsed.provider_stop_reason)
        self._last_finish = finish
        cost = self.prices.token_cost(self.profile.model, tokens, datetime.now(UTC).date())
        calls = list(parsed.tool_calls)
        payload = ModelCallPayload(
            status="ok",
            returned_model_id=parsed.returned_model_id,
            tokens=tokens,
            cost_usd=cost,
            finish_reason=finish,
            provider_finish_reason=parsed.provider_stop_reason,
            tool_calls=len(calls),
            **common,
        )
        await self.emit(EventType.MODEL_CALL, payload, step, Author.AGENT, response_ref)
        self._tokens["input"] += tokens.input or 0
        self._tokens["output"] += tokens.output or 0
        self._tokens["reasoning"] += tokens.reasoning or 0
        self._cost = None if cost is None or self._cost is None else self._cost + cost
        self._last_had_calls = bool(calls)
        self._pending = calls
        if not calls:
            self._reply = parsed.text
            await self.emit(
                EventType.AGENT_MESSAGE, AgentMessagePayload(text=self._reply), step, Author.AGENT
            )

    def _match(self, name: str, args: dict[str, Any]) -> ToolCallPart:
        for i, call in enumerate(self._pending):
            if call.tool_name == name and call.arguments == args:
                return self._pending.pop(i)
        for i, call in enumerate(self._pending):
            if call.tool_name == name:
                return self._pending.pop(i)
        return ToolCallPart(call_id=f"lc-{name}-{self._steps}", tool_name=name, arguments=args)

    async def run_tool(self, name: str, args: dict[str, Any]) -> str:
        """Run one tool call LangChain's tool node asked for, recorded as tool events."""
        async with self._tool_lock:
            return await self._run_tool(name, args)

    async def _run_tool(self, name: str, args: dict[str, Any]) -> str:
        call = self._match(name, args)
        step = self._steps
        self._tool_calls += 1
        asked = ToolCallPayload(
            call_id=call.call_id, tool_name=call.tool_name, arguments=call.arguments, source="mcp"
        )
        await self.emit(EventType.TOOL_CALL, asked, step, Author.AGENT)
        started = time.monotonic()
        outcome = await self.tools.call(call, self.store_raw)
        done = ToolResultPayload(
            call_id=call.call_id,
            is_error=outcome.result.is_error,
            reject_reason=outcome.reject_reason,
            latency_ms=round((time.monotonic() - started) * 1000, 1),
        )
        await self.emit(EventType.TOOL_RESULT, done, step, Author.TOOL, outcome.raw_ref)
        return tool_result_text(outcome.result)  # the text LangChain gives the model

    async def _error(self, kind: ErrorKind, infra: bool, error_class: str, message: str) -> None:
        info = ErrorPayload(
            kind=kind,
            infrastructure=infra,
            error_class=error_class,
            message=message,
            turn_no=self._turn,
            step_no=self._steps,
        )
        await self.emit(EventType.ERROR, info, self._steps, Author.SYSTEM)


def tool_result_text(part: ToolResultPart) -> str:
    """A tool result as the text handed to LangChain (the server's text, unchanged)."""
    return part.content if isinstance(part.content, str) else dumps(part.content)
