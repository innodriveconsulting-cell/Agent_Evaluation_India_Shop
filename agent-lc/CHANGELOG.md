# Changelog: agent-lc (LangChain backend)

Format: Keep a Changelog. `Unreleased` lists what the next setup changes. A version is
recorded in every session's manifest (`backend_version`), so each session names the code it
ran on.

## [Unreleased]

- **The worker survives a lost database connection.** Neon closes idle connections ("SSL
  error: unexpected eof"); a slot's or the heartbeat's next query then raised and the whole
  worker exited (Docker restarted it 13 times on 2026-11-03). Now the slot or heartbeat
  reconnects with backoff (1 s up to 30 s) and goes on; a turn the loss interrupted is closed
  as `infra_error` (`db_connection_lost`), since the worker's own heartbeat would otherwise keep
  it from the stale recovery. Tests kill the worker's connections (`pg_terminate_backend`);
  checked on Neon on 2026-11-04: the worker logged `db_connection_lost`, `db_reconnected` a
  second later, no restart.

## [0.4.0] - 2026-11-04

A file-by-file review of the code copied from the native backend and the harness on
2026-11-02. Every profile hash is unchanged (`tests/test_profiles.py`, `golden/baseline.json`).

- **Reasoning sent back for open models** (new, versioned): profile field `reasoning_replay`.
  On Chat Completions, `ReasoningChatOpenAI` keeps each answer's `reasoning_content` (or
  vLLM's `reasoning`) on the message and sends it back with that message in later requests,
  as LangChain's Anthropic and Gemini classes already do with their providers' reasoning;
  LangChain's `ChatOpenAI` drops the field (its documented scope). New versions with it on:
  `glm-5-3@0.5.0`, `deepseek-flash@0.5.0`, `gemma-4-31b@0.3.0`, `kimi-k3@0.3.0`,
  `sarvam-105b@0.3.0`, `gemma-4@0.3.0`. Older versions run as they did (no replay).
  `registry/model_settings.yaml` version 2 requires it for open models and refuses it for
  closed ones; it replaces `history_reasoning`, a native-backend setting this backend never
  read although the open profiles stated `replay`. Checked live on 2026-11-04 (two-turn runs
  on glm-5-3, deepseek-flash, gemma-4-31b through Sarvam): every earlier `reasoning_content`
  sent back exactly, within and across turns, all requests answered 200.
- **Failure classes for every provider:** a failed model call is classed from the recorded
  answer for every SDK (before, only OpenAI's were; an Anthropic or Gemini 429 or 5xx ended as
  `error` and was never retried by the experiment layer as `infra_error`). Connection and
  timeout failures without an answer are `infra_error` for every SDK.
- **Token prices only:** the `gpu_time` price kind is removed (it was never costed, yet passed
  the price check, so a self-hosted model's key would have blocked after one turn). Self-hosted
  models are priced per token by the owner; `gemma-4` (Modal) is refused `no_price` until then.
- **Profiles:** removed the fields this backend never used (`step_limit`,
  `runaway_ceiling_per_session`, `context`, `mcp_tools`, `agent_tools`,
  `params.parallel_tool_calls`); their former values stay a fixed part of the hash input
  (`profiles.LEGACY_HASH_FIELDS`). Older files' `history_reasoning` is read for their hashes
  only. The fake model is gone (`AGENT_ENABLE_FAKE`, `allow_fake`).
- **Manifest:** `params_sent` lists only what is sent (no `parallel_tool_calls`);
  `reasoning_replay` added; `window_tokens` from `registry/model_facts.yaml`.
- **Removed unused code:** `common/ids.py`, `common/constants.py`,
  `common/schemas/experiment.py`; trimmed `common/prompts.py` (system prompts only),
  `common/retry.py` (failure classes only), `common/db.py` (`connect` only, no `OBS_*`
  variables), `service/tools/mcp_io.py` (cue headers and helpers never used).
- **Settings:** `AGENT_MCP_TOKEN` replaces `HARNESS_UCP_TOKEN` (still read until 0.5.0).
  Logger `agent_lc.worker`. Stale harness and native-backend wording rewritten.
- **Registry:** `gemini-4-argon` model facts added (the expected failure is gone); the Argon
  apps join the `gemini` set; `fake-shopper` facts, the old prompt sets and the tool-task keys
  removed (in git history).

## [0.3.0] - 2026-11-02

Slim recording, `agent-contract@2`, schema `agent_lc_v1`. What the models receive is
unchanged (golden request bodies byte-identical for all 15 current profiles).

- **Recorded once, in order:** the trajectory (`user_message`, `model_call`, `tool_call`,
  `tool_result`, `agent_message`, `error`, `invocation_end`) and the exact raw bodies. Removed
  at record time: the `model_calls`, `tool_calls` and `agent_messages` tables, `thinking`
  events, the fingerprint, the reasoning classification, context share and estimate, the
  parsed message copy in `model_call`, the tool result copy in `tool_result`. All of it is in
  the raw bodies for the experiment layer.
- **Limits:** spend cap, plus one per-turn model call ceiling (cost guard). Removed: the
  per-session ceiling, the profile step limit, the per-turn reload of all session events.
- **Response parsers** (`agent_lc/parsers.py`) replace the adapters: only the reading of
  tokens, finish reason, tool calls (for call ids) and reply text; no request building, no
  reasoning extraction (it stays raw).
- Removed modules: harness contracts, adapters, conditions, outcome/payload/run schemas,
  fingerprint, OpenTelemetry export (`/sessions/{id}/otel`), context rebuild.
- **Contract:** `contract/agent-contract@2/` (generated files, conformance suite with
  trajectory checks); `python -m agent_lc export-contract`; `tests/test_contract.py`.
- **Schema `agent_lc_v1`** (`sql/agent_lc_v1/`, `sql/roles/agent_lc_v1.sql`); the spend cap
  reads the `model_call` events (index `events_model_call_key_idx`). Compose pins
  `AGENT_SCHEMA` to `agent_lc_v1` (override with `AGENT_LC_SCHEMA`). `agent_lc_v0` stays as
  history.
- `check-session` checks the trajectory: both raw bodies per model call, exactly one result
  per tool call, every body restoring to its sha256, checkpoints, cost.
- 150 tests (and 1 expected failure); 5,134 lines of source (0.2.0: about 9,700).
- Callers and key caps are per schema: `agent_lc_v1` starts with none (RUNBOOK steps 6, 7).

## [0.2.0] - 2026-11-02

Self-contained backend; no change to what is sent or recorded.

- **Own service code:** API, queue, worker, limits, key caps, recording, store, migrations and
  MCP client moved into `agent_lc.service` (copied from `agent/src/agent_server` at 68cdd32);
  shared types and response parsers into `agent_lc.common` (copied from `harness/src/harness`
  at 68cdd32). No import of `agent_server` or `harness` remains (`tests/test_boundaries.py`).
  Not brought over: the native engine and request builder, the fake model, the load-test
  tooling, the fake MCP server.
- **Data files** read from the shared `registry/` (models, prices, model facts, settings
  policy, profiles, system prompts, model sets), moved there with their bytes unchanged.
- **Build:** the image copies only `agent-lc/` and `registry/` (root `.dockerignore`
  allowlist); `requirements.in` lists its packages directly (lock unchanged).
- **Tests:** golden checks (`tests/test_golden.py`): for every current profile, the request
  bodies, fingerprints, tool calls, costs and manifest of one scripted turn against the real
  ucp-mcp, plus every profile hash (equal to the 30 rows in Neon `agent_lc_v0.agent_profiles`)
  and the sha256 of every data and SQL file. After the move the only difference is
  `backend_version`. API and worker tests now use the real ucp-mcp. 176 tests.
- `docs/SCHEMA.md`: the storage schema `agent_lc_v0` described for confirmation (unchanged).
- Default schema `agent_lc_v0` in the service settings (was `agent_v0` in the native copy).

## [0.1.0] - 2026-10-30 to 2026-11-01

LangGraph engine on the native backend's service code; schema `agent_lc_v0` (migrations
0001 to 0004); closed providers; Gemini JSON Schema variant; pre-production on Neon
Development (acceptance chat, conformance suite, Gemini 4 Argon check).
