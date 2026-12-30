# Experiment layer runbook (pre-production)

Docker on your machine, the registry `exp_v0` on the Neon **Development** branch, the agent
reached on agent-lc's network. Commands from the repo root. Start ucp-mcp and agent-lc first
(`agent-lc/RUNBOOK.md`).

## One-time setup (owner)

### 1. Build

```bash
docker compose -f experiment/docker-compose.yml --profile cli build
```

### 2. Caller key for the experiment layer

The agent stores only the key's sha256; the key is shown once.

```bash
docker compose -f agent-lc/docker-compose.yml run --rm agent-lc-cli caller create exp-runner
```

Copy `experiment/.env.example` to `experiment/.env` and paste the key into
`EXP_CALLER_KEY_ENV_V0` (the variable `backends.yaml` names for `env-v0`).

### 3. Schema `exp_v0` on Neon

With the owner's connection string (direct endpoint) on the command line only, never in a file:

```bash
EXP_MIGRATE_DATABASE_URL='postgresql://neondb_owner:...@<endpoint>.<region>.aws.neon.tech/neondb?sslmode=require' docker compose -f experiment/docker-compose.yml run --rm exp migrate
```

(PowerShell: `$env:EXP_MIGRATE_DATABASE_URL='...'; docker compose ... run --rm exp migrate`,
then `Remove-Item Env:EXP_MIGRATE_DATABASE_URL`.)

Then, as the owner in the Neon SQL editor, run `experiment/sql/roles/exp_v0.sql` (creates the
role `exp_rw` with SQL, no DELETE). Do **not** create the role in the Neon Console: Console
roles get `neon_superuser` (read, write and delete on every schema), which cannot be revoked.
Set its password in the SQL editor (`ALTER ROLE exp_rw PASSWORD '...';`) and put its
**pooled** URL in `experiment/.env` as `EXP_DATABASE_URL`.

## Each experiment

```bash
# 1. check (no spend): runs, profile hashes, versions, config id
docker compose -f experiment/docker-compose.yml run --rm exp validate experiments/<name>.yaml
# 2. write it to the registry (no spend)
docker compose -f experiment/docker-compose.yml run --rm exp enqueue experiments/<name>.yaml
# 3. run it (spends; only with the owner's yes on size and cost)
docker compose -f experiment/docker-compose.yml run --rm exp run <config id>
# 4. what ran and where the records are
docker compose -f experiment/docker-compose.yml run --rm exp status <config id>
docker compose -f experiment/docker-compose.yml run --rm exp report <config id> --out out/<name>.md
docker compose -f experiment/docker-compose.yml run --rm exp runs <config id> --out out/<name>-runs.csv
```

`out/` is `experiment/out/` on your machine (gitignored). If `run` is interrupted, run the same
command again: it continues where it stopped and sends no turn twice.

## Smoke test (build step 5, a few cents)

`experiments/smoke-single.yaml` (gemma-4-31b, one single-turn request) and
`experiments/smoke-multi.yaml` (the same app, a two-turn request), each one run. After each:
`report`, then check its session with
`docker compose -f agent-lc/docker-compose.yml run --rm agent-lc-cli check-session <session id>`.

## Tests

```bash
docker compose -f experiment/docker-compose.yml --profile test run --rm exp-test
docker compose -f experiment/docker-compose.yml --profile test down
```
