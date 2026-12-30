# Storage schema `agent_lc_v1` (agent-contract@2)

What the LangChain backend stores on Neon (Development branch, database `neondb`) since
2026-11-02 (agent-lc 0.3.0): **each session's trajectory once, in order, with the exact raw
bodies, and nothing derived from them.** Migrations: `agent-lc/sql/agent_lc_v1/0001_base.sql`,
`0002_views.sql`; roles: `agent-lc/sql/roles/agent_lc_v1.sql`. The earlier schema `agent_lc_v0`
(agent-contract@1, with projection tables and fingerprints) stays on Neon unchanged as the
record of the sessions before this date.

## Principles

- **One writer.** Only this backend writes `agent_lc_v1`, as role `agent_lc_rw` (API and
  worker). The owner (`neondb_owner`) applies migrations and writes the key caps.
- **Nothing is deleted.** `agent_lc_rw` has no DELETE anywhere. Events and raw bodies are never
  updated after they are written.
- **Raw first, stored once.** Every model request and response and every tool result is stored
  as the exact bytes before anything parses it, keyed by its sha256 within the session.
- **The trajectory holds only what is not in a raw body**: who, when, which call, status,
  tokens and cost (the spend cap needs them while the turn runs). Reasoning, text, tool calls
  as the model wrote them, what the model was shown: in the raw bodies.
- **Readers use the views.** The experiment layer (role `exp_reader`) has SELECT on the five
  `x_*` views and nothing else.

## Tables

| Table | One row per | Written by | What it holds |
|---|---|---|---|
| `callers` | API caller | `agent_lc caller create` | `caller_id`, the key's sha256 only, `revoked_at` |
| `agent_profiles` | profile version | API at start-up | `profile_hash`, app, version, profile and registry entry (JSON); start-up refuses a changed hash |
| `api_keys` | provider key | owner | key label (an environment variable name), `cap_usd`, `stop_usd`, `counts_from` |
| `sessions` | conversation | API | caller, app, user, `profile_hash`, `manifest` (versions, below), `next_seq`, `turns` |
| `invocations` | turn | API creates, worker closes | status, reason, last finish reason, run options, model calls (`steps`), tool calls, tokens (input, output, reasoning), cost, start and end |
| `turn_jobs` | `POST /run` | API queues, worker claims | the queue: message, provider, model, key label, `max_calls`, order per session, claim and heartbeat |
| `raw_payloads` | exact body | worker | `ref` = `raw:<session_id>:<sha256>`, source (provider or tool name), `encoding` (`utf-8`, or `gzip+base64` for 1 KB or more), body, sha256 and size of the original bytes |
| `events` | step of the trajectory | worker (API for `session_created`) | `(session_id, seq)`, turn, step, author, type, payload, `raw_ref` |
| `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations` | LangGraph state | LangGraph's `setup()` | the agent's conversation state per thread (= session), so the next turn continues it; not an analysis source |
| `schema_migrations` | applied file | owner | file name and sha256 |

No `model_calls`, `tool_calls` or `agent_messages` tables: those were copies of what the
events and raw bodies hold.

## The trajectory (event types, in order of `seq`)

| Event | Payload | Content in the raw body |
|---|---|---|
| `session_created` | caller, app, user, profile hash, manifest | |
| `user_message` | the message, run options | |
| `model_call` | provider, requested and returned model, key label, status or error class, HTTP status, tokens, cost, price table, latency, finish reason (normalised and verbatim), tool calls asked | `raw_request_ref`: what the model received (system prompt, history, tools as the SDK sent them, settings); `raw_response_ref`: reasoning, text, tool calls with arguments |
| `tool_call` | call id, tool name, arguments as the model sent them | |
| `tool_result` | call id, `is_error`, `reject_reason` (`invalid_arguments` when ucp-mcp refused), latency | `raw_ref`: ucp-mcp's answer, unchanged |
| `agent_message` | the reply text | |
| `error` | where, infrastructure or not, error class | |
| `invocation_end` | status, reason, totals | |

Where reasoning is in a raw response: OpenAI Responses `output[]` items of type `reasoning`
(`summary`); Anthropic `content[]` blocks of type `thinking`; Gemini parts with
`thought: true` (Argon and Flash-Lite return only a `thoughtSignature`); Chat Completions
(Sarvam) `choices[0].message.reasoning_content`.

## The session manifest

`backend`, `backend_version`, `contract_version` (`agent-contract@2`), `profile_hash`,
`profile_ref`, `provider`, `model`, `model_pinned`, `registry_hash`, `params_sent`,
`reasoning_default`, `reasoning_visibility_expected`, `window_tokens`, `scaffold`,
`system_prompt_sha256`, `price_table_sha256`, and from ucp-mcp: `mcp_endpoint`,
`catalog_version`, `index_hash`, `mcp_tools_sha256`, `mcp_tools`, `health_ms`.

## Views

| View | Shows |
|---|---|
| `x_sessions` | sessions with profile version, profile, manifest, turns, last status |
| `x_invocations` | turns with their totals |
| `x_events` | the trajectory |
| `x_raw_payloads` | raw bodies with encoding and size |
| `x_spend` | cost per day, provider, key and app (from the `model_call` events) |

## Limits while a turn runs

- **Spend cap:** a key is blocked when its spend since `counts_from` plus $0.02 per model call
  running turns may still make reaches `stop_usd`; the turn ends as `budget_blocked`. A call
  with no known price blocks its key.
- **One model call ceiling per turn** (the profile's `runaway_ceiling_per_turn`, 50 by default;
  `run_options.max_model_calls` may lower it), as a cost guard: LangGraph's own default would
  allow over 10,000 steps. The turn ends as `step_limit`.
- Nothing else is limited: no context guard, no per-session ceiling. A provider refusal for
  length ends the turn as `context_overflow`.
- Concurrency: `AGENT_PROVIDER_LIMITS` (2 per provider), `AGENT_WORKER_SLOTS` (4).

