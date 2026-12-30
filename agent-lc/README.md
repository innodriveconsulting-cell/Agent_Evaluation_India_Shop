# agent-lc: the LangChain/LangGraph agent backend

The LangChain agent backend: the shopping agent run with LangChain's `create_agent` on
different models, recording each session's trajectory once, in order, with the exact raw
bodies, for the experiment layer to analyse (`agent-contract@2`, schema `agent_lc_v1`, since
0.3.0 on 2026-11-02). The native backend (`agent/`) stays on `agent-contract@1`.

## What this layer owns

agent-lc is self-contained: it imports no code from `agent/` or `harness/`
(`tests/test_boundaries.py` checks it). It owns:

| Part | Where |
|---|---|
| Agent loop (LangGraph) and the provider classes | `src/agent_lc/engine.py` |
| Response parsers (tokens, finish reason, tool calls, reply text) | `src/agent_lc/parsers.py` |
| API, queue, worker, spend cap, recording, store, MCP client | `src/agent_lc/service/` (first copied from `agent/src/agent_server` at 68cdd32) |
| Shared types: messages, raw payloads, registry, prices, prompts | `src/agent_lc/common/` (first copied from `harness/src/harness` at 68cdd32) |
| Storage schema `agent_lc_v1` and roles | `sql/`, described in [`docs/SCHEMA.md`](docs/SCHEMA.md) |
| Contract files and conformance suite | [`../contract/agent-contract@2/`](../contract/agent-contract@2/README.md) |
| CLI, record check, chat script | `src/agent_lc/__main__.py`, `check.py`, `scripts/chat.ps1` |

It reads its data files (models, prices, model facts, settings policy, profiles, system
prompts, model sets) from the shared [`../registry/`](../registry/README.md), and its tools
from the running ucp-mcp. Changes: [`CHANGELOG.md`](CHANGELOG.md).

| | native (`agent/`) | LangChain (`agent-lc/`) |
|---|---|---|
| Agent loop | our scaffold and engine (`agent_server.engine`) | `langchain.agents.create_agent` (a LangGraph graph) |
| Model client | our adapters (official SDKs) | `langchain_openai.ChatOpenAI` (Chat Completions) |
| Earlier reasoning sent back | yes (`reasoning_content`, `history_reasoning: replay`) | yes for every model since 0.4.0: LangChain's Anthropic and Gemini classes keep their providers' reasoning (the APIs require it with tool use); OpenAI Responses keeps its reasoning items; for open models `ReasoningChatOpenAI` sends `reasoning_content` back (profiles with `reasoning_replay: true`), which plain `ChatOpenAI` drops (LangChain's documented scope) |
| Retries | the harness retry policy | LangChain's default (none set, so the OpenAI SDK's 2) |
| Turn call limit | our engine | LangChain's `ModelCallLimitMiddleware` (one per-turn ceiling, a cost guard) |
| Context guard (warn 0.7, stop 0.9) | yes | none (LangChain has none by default) |
| Spend cap per key | yes | yes |
| Output budget field | `max_tokens` | `max_completion_tokens` (Sarvam honours it, checked 2026-10-30) |
| `tool_choice`, `parallel_tool_calls` | sent (`auto`, `true`) | not sent (provider defaults) |
| Conversation state | our event log, rebuilt per turn (failed turns left out) | LangGraph's checkpointer, thread id = session id |
| Recording | events, projections, fingerprints (`agent-contract@1`) | the trajectory and raw bodies only (`agent-contract@2`) |
| Schema | `agent_v0` | `agent_lc_v1` (plus LangGraph's checkpoint tables); `agent_lc_v0` kept as history |
| Same in both | API and queue (each backend's own copy), profiles (`registry/profiles`), model settings policy (`registry/model_settings.yaml`), system prompt, MCP tools exactly as served, prices | |

Everything else in LangChain is left at its defaults, with one documented addition since
0.4.0: open models get their reasoning back like closed models do (`reasoning_replay`).

## Closed models (Phase 3)

The engine picks LangChain's class from the registry entry's adapter: `openai_compatible` ->
`ChatOpenAI` on Chat Completions (open models; `ReasoningChatOpenAI`, a subclass that sends
`reasoning_content` back, when the profile sets `reasoning_replay: true`); `openai` ->
`ChatOpenAI` on the Responses API;
`anthropic` -> `ChatAnthropic` (a subclass that only swaps in the recording `httpx2` client,
since the Anthropic SDK uses `httpx2` and the class takes no client parameter); `google` ->
`ChatGoogleGenerativeAI` (the recording transport through `client_args`). Closed models get
the 16,384 output budget and only the setting that makes reasoning visible
(`agent_lc.engine.VISIBILITY`); no sampling parameter and no effort. Known LangChain
behaviours, recorded and not corrected (`docs/agent_closed_check_3a.md`): the Gemini schema
conversion turns `catalog.context` into a string; `ModelCallLimitMiddleware` writes "Model call
limits exceeded" into the thread when it ends a turn; reasoning is sent back for OpenAI
(Responses), Anthropic and Gemini by LangChain itself, and on Chat Completions by
`ReasoningChatOpenAI` (0.4.0). One profile variant exists for Gemini: a
profile with `tool_schema: json_schema` (apps `gemini-flash-jsonschema`,
`gemini-flash-lite-jsonschema`) sends each tool's served schema as JSON Schema instead of
through LangChain's conversion (`JsonSchemaChatGoogle`; 3a report, section 5a).

## How it records

Each item once, in order (details: [`docs/SCHEMA.md`](docs/SCHEMA.md)):

- **Model calls:** an HTTP transport inside the LangChain class's client stores every raw
  request and response body before LangChain sees it. A `model_call` event points to both and
  holds tokens and cost (read by `parsers.py` from the raw response; the spend cap needs them).
  The model's reasoning (summaries for closed models, `reasoning_content` for open models),
  text and tool calls stay in the raw response; what was sent back is in the next raw request.
- **Tools:** this backend's MCP tool session (`agent_lc.service.tools.mcp`: `X-Session-Id`,
  raw records), wrapped as LangChain tools (`McpTool`, a thin adapter: names, descriptions and
  schemas come live from ucp-mcp at every session). A `tool_call` event holds the call as the
  model sent it; a `tool_result` event points to ucp-mcp's raw answer. `langchain-mcp-adapters`
  is not used: it needs `mcp<2`, while this client runs on `mcp` 2.3.0.
- **Conversation state:** LangGraph's own, as a real deployment keeps it: the Postgres
  checkpointer (`langgraph-checkpoint-postgres`), whose tables the library creates in
  `agent_lc_v1` when `migrate` runs its `setup()`. The thread id is our session id and each
  turn passes only the new user message; what LangGraph sends back shows in the raw requests.

## Pre-production (your machine, Neon Development)

Docker on your machine, the database on Neon (`agent_lc_v1`), the tools from ucp-mcp, and you
as the shopper in PowerShell: [`RUNBOOK.md`](RUNBOOK.md). In short:

```powershell
docker compose -f agent-lc/docker-compose.yml up -d
$env:AGENT_CALLER_KEY = Read-Host "caller key"
.\agent-lc\scripts\chat.ps1 -Models glm-5-3,gpt-5-4   # or -Set all (registry/model_sets.yaml)
docker compose -f agent-lc/docker-compose.yml run --rm agent-lc-cli check-session <session ids>
```

A model is chosen by its app (one profile); several models get one session each, in
parallel. `check-session` checks what the sessions left in the database: the trajectory complete and
in order, raw bodies restored to their sha256, LangGraph's checkpoints, cost. 

## Run (local, from the repo root)

```bash
export AGENT_DATABASE_URL=postgresql://<user>@<local-host>:<port>/<db>   # a local Postgres
cd agent-lc
PYTHONPATH=src python -m agent_lc migrate          # agent_lc_v1
PYTHONPATH=src python -m agent_lc caller create me
AGENT_MCP_URL=http://127.0.0.1:8765/mcp PYTHONPATH=src python -m agent_lc serve --port 8771 --workers 2
```

The API is `agent-contract@2` (`POST /run`, sessions, events, `GET /health` with
`backend: langchain` and the library versions). An `api_keys` row (spend cap) is needed per
provider key, in `agent_lc_v1.api_keys`.

Docker: `docker compose -f agent-lc/docker-compose.yml build`; tests in the dev image:
`docker compose -f agent-lc/docker-compose.yml --profile test run --rm agent-lc-test`
(ruff, mypy, pytest against a throwaway Postgres).

On Neon, `AGENT_CHECKPOINTER_DATABASE_URL` names the direct endpoint for LangGraph's
checkpointer (it sets `search_path` as a connection option, which the pooler does not pass
on); unset, the checkpointer uses `AGENT_DATABASE_URL`.

## Tests

```bash
cd agent-lc && AGENT_TEST_DATABASE_URL=postgresql://<user>@<local-host>:<port>/postgres \
  python -m pytest -q
```

In the dev image (`agent-lc-test`, which joins ucp-mcp's network): the engine against scripted
provider servers (an in-process tool stub for the narrow engine tests); the API, the worker and
the golden checks against the real ucp-mcp (`AGENT_GOLDEN_MCP_URL`, local and read-only, no
model is called); the queue, key caps, recovery, migration, views and recording against a
throwaway Postgres. `AGENT_GOLDEN_WRITE=1` rewrites the golden files for a deliberate change
(review the diff). The contract suite (`contract/tests`) runs against a live backend:
`AGENT_CONTRACT_URL=http://127.0.0.1:8771 AGENT_CONTRACT_KEY=<key> AGENT_CONTRACT_APP=<app>`.

## Lock files

`requirements.lock` and `requirements-dev.lock` are generated by `pip-compile
--generate-hashes` (pip-tools 7.6.2) from this folder's `.in` files (unchanged on
2026-11-02, when the `.in` files stopped including the native backend's). From the repo
root:

```bash
docker run --rm -v "$PWD:/w" -w /w/agent-lc python:3.12.15-slim sh -c "pip install -q pip-tools==7.6.2 && pip-compile -q --generate-hashes --allow-unsafe --strip-extras -o requirements.lock requirements.in && pip-compile -q --generate-hashes --allow-unsafe --strip-extras -o requirements-dev.lock requirements-dev.in"
```
