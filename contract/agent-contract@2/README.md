# agent-contract@2

The contract of the LangChain backend since 2026-11-02 (agent-lc 0.3.0, schema
`agent_lc_v1`). The API is the same as `agent-contract@1` (`POST /run`, `/run_sse`, sessions,
events, jobs, `GET /health`; `/sessions/{id}/otel` is gone). What changed is the recording:
**the trajectory once, in order, with the exact raw bodies, and nothing derived from them**.
The native backend stays on `agent-contract@1` (`contract/` one level up).

| File | What it is |
|---|---|
| `openapi.json` | The API (generated from agent-lc's FastAPI app) |
| `events.schema.json` | The event envelope and one JSON Schema per event type's payload |
| `tests/conformance.py` | Checks any running backend against @2 |
| `tests/test_conformance.py` | Runs the checks when `AGENT_CONTRACT_URL` is set |

Both JSON files are generated, never edited by hand (from the repo root):

```bash
docker compose -f agent-lc/docker-compose.yml --profile test run --rm \
  -v "$PWD/contract:/app/contract" agent-lc-test python -m agent_lc export-contract /app/contract/agent-contract@2
```

`agent-lc/tests/test_contract.py` fails when these files differ from what the code generates.

## The trajectory (events, one per step, in order of `seq`)

| Event | Payload holds | The content is in |
|---|---|---|
| `session_created` (seq 0) | caller, app, user, profile hash, manifest (versions) | |
| `user_message` | the user's message, run options | the payload |
| `model_call` | provider, model ids, key label, status or error class, HTTP status, tokens, cost, latency, finish reason (normalised and verbatim), number of tool calls asked | `raw_request_ref` (what the model received: system prompt, history, tools as the SDK sent them) and `raw_response_ref` (reasoning, text, tool calls with arguments) |
| `tool_call` | call id, tool name, arguments as the model sent them | the payload |
| `tool_result` | call id, `is_error`, `reject_reason`, latency | `raw_ref`: the tool server's answer, unchanged |
| `agent_message` | the reply text | the payload |
| `error` | where, infrastructure or not, error class | |
| `invocation_end` | status, reason, totals (model calls, tool calls, tokens, cost) | |

Where each provider puts reasoning in the raw response: OpenAI Responses `output[].type ==
"reasoning"` (`summary`); Anthropic `content[].type == "thinking"`; Gemini
`candidates[0].content.parts[]` with `thought: true` (Gemini 4 Argon and 3.5 Flash-Lite return
only a `thoughtSignature`); Chat Completions (Sarvam: GLM, DeepSeek, Kimi, Sarvam) `choices[0].
message.reasoning_content`. Raw bodies of 1 KB or more are `gzip+base64`; decode, then check
the sha256.

Read views for the experiment layer (role `exp_reader`): `x_sessions`, `x_invocations`,
`x_events`, `x_raw_payloads`, `x_spend`. Statuses: `completed`, `output_limit`, `step_limit`
(the per-turn model call ceiling), `context_overflow`, `budget_blocked`, `infra_error`,
`error`.

Run the conformance checks against a running backend:

```bash
AGENT_CONTRACT_URL=http://127.0.0.1:8771 AGENT_CONTRACT_KEY=<key> AGENT_CONTRACT_APP=<app> \
  python -m pytest -q "contract/agent-contract@2/tests"
```
