# System test of the experiment layer (designed 2026-11-03)

What it proves: the whole stack (exp-server, agent-lc, ucp-mcp, Neon) run as a real
experiment, with one model per provider, concurrent conversations, and single and multi-turn
requests, leaves a complete and correct record for every run, and survives the failures a
real experiment meets. Requests: `system-test@0.1.0` (test data, not study data). Apps:
gpt-5-4 (OpenAI), haiku (Anthropic), gemini-flash (Google), gemma-4-31b (Sarvam/Modal).

Commands below are `exp <command>` = `docker compose -f experiment/docker-compose.yml run
--rm exp <command>`.

## A. Normal runs at realistic scale

| Spec | Runs | Turns | Expected cost (cap) |
|---|---|---|---|
| `experiments/system-single.yaml` | 4 apps x 5 requests x 2 repeats = 40 | 40 | about $0.90, worst $1.60 ($3) |
| `experiments/system-multi.yaml` | 4 apps x 3 requests x 2 repeats = 24 | 56 | about $1.90, worst $3.20 ($5) |

Costs from past turns per app in `agent_lc_v1` (gpt-5-4 $0.033, haiku $0.025, gemini-flash
$0.025, gemma-4-31b $0.007 per turn on average); later turns of a conversation cost more.
8 conversations in flight; agent-lc runs at most 2 turns per provider at once, the rest queue.

**Pass:** every run `done` (or a recorded agent status such as `step_limit`; an `infra_error`
retried in a new session is fine and listed in the report); `exp audit` OK; the report's
environment unchanged from start to end.

## B. Faults, on purpose

| Test | How | Pass |
|---|---|---|
| Kill and resume | During `exp run` of system-single, after about 15 runs are done, stop the container (`docker stop`). Wait 70 s, then `exp run <config id> --stale-s 60` | every run finishes; no turn sent twice (`exp audit` OK: one invocation per turn, no unknown turns); the runs that were in flight continue in their own sessions |
| Budget stop | `experiments/system-budget.yaml` (gemma-4-31b, 5 runs, budget $0.06, reserve $0.04 per turn) | experiment `stopped`, reason `budget: ...`; 3 or 4 runs done, the rest `stopped`; spend under $0.06 |
| Live refusals (done 2026-11-03) | `exp validate experiments/system-refuse.yaml` (haiku@0.1.0); `validate` with `EXP_CALLER_KEY_ENV_V0` empty | both refused, exit 1, nothing spent: **passed** |

## C. Completeness audit

`exp audit <config id>` after each experiment: through the agent API only, for every run's
last attempt, the session exists on the run's app and user; turns sent = turns planned; each
recorded invocation is in the session with the same turn, status and cost; events have no
`seq` gaps, start with `session_created`; per turn one `user_message` with the text sent, one
`invocation_end` last with the turn's status, raw bodies named for every model call and tool
result, tool calls and results paired by call id; no turn the registry does not know.
Checked against six kinds of damaged record in tests (`tests/test_audit.py`); passed on both
smoke experiments.

## D. Reproducibility

`exp enqueue` of system-single a second time: `already enqueued`, same config id, no new
runs. `exp validate` from the host (`backends.host.yaml` aside) and from Docker give the same
request-set sha256.

## Order and spend

1. Part B budget stop (under $0.06).
2. Part A system-single with the kill and resume (about $0.90).
3. Part A system-multi (about $1.90).
4. Part D, then `exp report` and `exp audit` for each, written to `experiment/out/`.

Total expected about $2.90, worst about $4.90; every experiment has its own cap and each
provider key its spend stop in agent-lc.
