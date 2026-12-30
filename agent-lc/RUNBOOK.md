# Runbook: the LangGraph agent on your machine, against Neon (pre-production)

Target: `agent-lc` (API and worker) and `ucp-mcp` in Docker Desktop on your machine, both on
the Neon **Development** branch; you chat with the agent from PowerShell; every record lands
in Neon `agent_lc_v1` (since agent-lc 0.3.0, 2026-11-02: the trajectory once, with the raw
bodies; [`docs/SCHEMA.md`](docs/SCHEMA.md)). `agent_lc_v0` keeps the sessions before that.
Why and what is still open: [`../docs/agent_preprod_readiness.md`](../docs/agent_preprod_readiness.md).

Rules: the owner's connection string is typed into the shell for one command and never saved;
`.env` files are gitignored and never committed; nothing here touches `obs_v0`, `obs_v1` or
`base_schema_v0` except ucp-mcp's read-only role reading the catalog.

All commands: PowerShell, from the repo root (`AI_Research`), branch `feature/agent-exp-split`.

## 0. Once: what you need

- Docker Desktop running (Linux containers), Git, PowerShell 5.1 or 7.
- In the Neon console, Development branch: the **owner** connection string (role
  `neondb_owner`, **direct** endpoint, host without `-pooler`), shown, copied, not saved.
- The provider keys you want to use (OpenAI, Anthropic, Google, Sarvam).
- If scripts are blocked: `Set-ExecutionPolicy -Scope Process Bypass` (this window only).

## 1. The tool server (ucp-mcp) on Neon

```powershell
cd ucp-mcp
Copy-Item .env.example .env     # once; put DATABASE_URL = ucp_mcp_ro on the POOLED endpoint
docker compose up -d --build
docker compose run --rm ucp-mcp-test     # the golden checks; expect them to pass
cd ..
```

This also creates the Docker network `ucp-mcp_default` that `agent-lc` joins.

## 2. Build the agent image

```powershell
docker compose -f agent-lc/docker-compose.yml build
docker compose -f agent-lc/docker-compose.yml --profile test run --rm agent-lc-test   # ruff, mypy, tests (local Postgres + the running ucp-mcp, no spend)
```

## 3. Create `agent_lc_v1` on Neon (owner, once; your go)

**Done on 2026-11-02** with your go, through the Neon tools (details in
[`docs/SCHEMA.md`](docs/SCHEMA.md), last section); running the command below is an optional
check and prints `nothing (up to date)`. The compose file pins `AGENT_SCHEMA` to `agent_lc_v1`
(your `.env` value is overridden).

```powershell
$env:AGENT_MIGRATE_DATABASE_URL = Read-Host "owner URL (direct endpoint)"
docker compose -f agent-lc/docker-compose.yml run --rm agent-lc-cli migrate
Remove-Item Env:AGENT_MIGRATE_DATABASE_URL
```

Expected output: `agent_lc_v1 applied: 0001_base, 0002_views` and `LangGraph checkpointer
tables set up by the library`. Running it again prints `nothing (up to date)`.
(`agent_lc_v0` was created on 2026-10-31 and is left as it is.)

## 4. Roles (owner, once)

The role `agent_lc_rw` exists (created 2026-10-31 from
[`sql/roles/agent_lc_rw.sql`](sql/roles/agent_lc_rw.sql), password set by you). For the new
schema, run [`sql/roles/agent_lc_v1.sql`](sql/roles/agent_lc_v1.sql) in the Neon SQL editor
(Development branch, database `neondb`) after step 3, then its check query: `agent_lc_rw` has
SELECT, INSERT, UPDATE and no DELETE; `exp_reader` has SELECT on the five `x_*` views.
**Done on 2026-11-02** together with step 3.

## 5. `agent-lc/.env`

```powershell
Copy-Item agent-lc/.env.example agent-lc/.env
notepad agent-lc/.env
```

Fill in `AGENT_DATABASE_URL` (agent_lc_rw, **pooled** endpoint), `AGENT_CHECKPOINTER_DATABASE_URL`
(agent_lc_rw, **direct** endpoint) and the provider keys you use.

## 6. Spend caps (owner, once per key)

Caps are per schema: `agent_lc_v1` starts with none. In the SQL editor, one row per key you
put in `.env` (the values are your choice; these are an example):

```sql
INSERT INTO agent_lc_v1.api_keys (key_label, provider, cap_usd, stop_usd, counts_from) VALUES
  ('OPENAI_API_KEY',    'openai',    6, 5, now()),
  ('ANTHROPIC_API_KEY', 'anthropic', 6, 5, now()),
  ('GOOGLE_API_KEY',    'google',    6, 5, now()),
  ('SARVAM_API_KEY',    'sarvam',    6, 5, now());
```

A key is blocked when its spend since `counts_from` plus a reserve for the turns running on it
reaches `stop_usd`. The reserve is $0.02 per model call a running turn may still make (up to
50 calls a turn, so up to $1 per turn in flight): keep `stop_usd` at least $2 above what you
plan to spend, or turns end as `budget_blocked` early. Raise a cap later with `UPDATE
agent_lc_v1.api_keys SET cap_usd = ..., stop_usd = ... WHERE key_label = ...`.

## 7. A caller key (once per schema: your `agent_lc_v0` key does not work in `agent_lc_v1`)

```powershell
docker compose -f agent-lc/docker-compose.yml run --rm agent-lc-cli caller create me
```

The key is printed once. Keep it in your password manager; for a session set it with
`$env:AGENT_CALLER_KEY = Read-Host "caller key"` (never in a file).

## 8. Start and check health

```powershell
docker compose -f agent-lc/docker-compose.yml up -d
Invoke-RestMethod http://127.0.0.1:8771/health | Select-Object status, backend, backend_version, contract_version
```

Expect `status ok`, `backend langchain`, `backend_version 0.3.0 (...)`, `contract
agent-contract@2`; `mcp.catalog_version` `cv-e414031f1dda`.

## 9. Chat as the shopper

```powershell
$env:AGENT_CALLER_KEY = Read-Host "caller key"
.\agent-lc\scripts\chat.ps1 -Models gpt-5-4               # one model
.\agent-lc\scripts\chat.ps1 -Models glm-5-3,gpt-5-4       # two at once
.\agent-lc\scripts\chat.ps1 -Set all                      # a named set (registry/model_sets.yaml)
```

Type a request (`a white shirt under Rs 700`), read each model's reply, then a follow-up
(`is there anything cheaper?`): it goes to each model's own session. `/models`, `/use a,b`,
`/new`, `/quit`. On `/quit` it prints each model's session ids, turns, status and cost, and
the command for step 10. One message without the prompt: `-Message "..."`. Other options:
`-UserId`, `-MaxModelCalls`, `-Url`.

The same with plain `Invoke-RestMethod` (one turn, waits for the reply):

```powershell
$body = @{ app = "gpt-5-4"; user_id = "me"; message = "a white shirt under Rs 700" } | ConvertTo-Json
$r = Invoke-RestMethod -Method Post http://127.0.0.1:8771/run -Headers @{ Authorization = "Bearer $env:AGENT_CALLER_KEY" } -ContentType "application/json" -Body $body
$r.result.reply; $r.session_id
```

Add `session_id = $r.session_id` to the next body to continue the conversation.

## 10. Check what Neon holds

```powershell
docker compose -f agent-lc/docker-compose.yml run --rm agent-lc-cli check-session <session ids>
```

Per session: turns with their model calls, tool calls and cost; the trajectory by event type;
every model call with its raw request and response, every tool call with exactly one result and
its raw body; every raw body restored and matched to its sha256; LangGraph's checkpoints for
the thread. Ends with `OK`, or lists each problem and exits 1. (Sessions in `agent_lc_v0`:
`$env:AGENT_LC_SCHEMA = "agent_lc_v0"` first, with the 0.2.0 image.)

## 11. Stop

```powershell
docker compose -f agent-lc/docker-compose.yml down     # Neon keeps everything
```

## When something is wrong

| Symptom | Cause and fix |
|---|---|
| `409 no_key_cap` | no `api_keys` row for that key (step 6) |
| `409 no_price` | the model has no verified price in `registry/prices.yaml` |
| `401 unauthorized` | `$env:AGENT_CALLER_KEY` not set or wrong (step 7) |
| turn `budget_blocked` | spend plus reserve reached `stop_usd` (step 6) |
| health `degraded`, MCP not reachable | ucp-mcp not running, or started after agent-lc: `docker compose -f agent-lc/docker-compose.yml up -d --force-recreate` |
| worker log: connection error at the first turn naming `options` or `search_path` | `AGENT_CHECKPOINTER_DATABASE_URL` is on the pooler; use the direct endpoint |
| first request slow or a timeout after a quiet hour | Neon's compute was asleep; the backend retries while it wakes |
| a turn still running when chat.ps1 gives up | it keeps running in the worker; read it later with `GET /sessions/<id>/events` |

Logs: `docker compose -f agent-lc/docker-compose.yml logs -f agent-lc-worker`.
