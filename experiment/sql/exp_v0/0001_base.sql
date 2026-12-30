-- exp_v0: the experiment layer's registry (2026-11-03): what was asked to run, what ran, and
-- where each run's records are in the agent backend. No analysis tables.
--
-- Rules
--   Writer     only the experiment layer (role exp_rw) writes here; no DELETE.
--   Readers    the researcher (owner) and analysis tools, read-only.
--   Records    the agent's own records (turns, events, raw bodies) stay in the backend's
--              schema; this schema keeps the session and invocation ids that point to them.
-- The migrate runner creates the schema and its ledger (schema_migrations) first.

-- One experiment = one config id: the spec, the request set's bytes, each agent's profile
-- hash and each backend's versions (validate.py).
CREATE TABLE exp_v0.experiments (
    config_id           TEXT PRIMARY KEY CHECK (config_id ~ '^cfg-[0-9a-f]{16}$'),
    name                TEXT NOT NULL,
    description         TEXT NOT NULL DEFAULT '',
    spec                JSONB NOT NULL,
    spec_path           TEXT,
    mode                TEXT NOT NULL CHECK (mode IN ('single_turn', 'multi_turn')),
    user_source         TEXT NOT NULL,
    request_set         TEXT NOT NULL,
    request_set_sha256  TEXT NOT NULL CHECK (request_set_sha256 ~ '^[0-9a-f]{64}$'),
    repeats             INTEGER NOT NULL CHECK (repeats >= 1),
    seed                BIGINT NOT NULL,
    concurrency         INTEGER NOT NULL CHECK (concurrency >= 1),
    budget_usd          NUMERIC NOT NULL CHECK (budget_usd > 0),
    runs_total          INTEGER NOT NULL,
    status              TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued', 'running', 'stopped', 'finished')),
    stop_reason         TEXT,
    environment_changed BOOLEAN,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at          TIMESTAMPTZ,
    finished_at         TIMESTAMPTZ
);

-- The request set as it was when the experiment was enqueued (the file may not be edited,
-- but this copy makes the registry complete on its own).
CREATE TABLE exp_v0.request_sets (
    ref         TEXT NOT NULL,
    sha256      TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    body        JSONB NOT NULL,
    stored_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (ref, sha256)
);

-- The agents of an experiment: a profile on a backend (one stack). An agent is stopped when
-- the backend refuses its key (no_key_cap, no_price) or the key hits its stop.
CREATE TABLE exp_v0.experiment_agents (
    config_id       TEXT NOT NULL REFERENCES exp_v0.experiments,
    agent_key       TEXT NOT NULL,              -- <backend>:<app>@<version>
    backend         TEXT NOT NULL,
    backend_url     TEXT NOT NULL,
    records_schema  TEXT,                       -- where the backend keeps its records
    app             TEXT NOT NULL,
    version         TEXT NOT NULL,
    profile_hash    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'stopped')),
    stop_reason     TEXT,
    PRIMARY KEY (config_id, agent_key)
);

-- Each backend's GET /health when the experiment was enqueued (start) and when it ended.
CREATE TABLE exp_v0.environment_snapshots (
    config_id         TEXT NOT NULL REFERENCES exp_v0.experiments,
    backend           TEXT NOT NULL,
    phase             TEXT NOT NULL CHECK (phase IN ('start', 'end')),
    health            JSONB NOT NULL,
    contract_version  TEXT,
    backend_version   TEXT,
    catalog_version   TEXT,
    index_hash        TEXT,
    mcp_tools_sha256  TEXT,
    taken_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (config_id, backend, phase)
);

-- One run = one agent x request x repeat: one simulated user. Positions are a seeded
-- shuffle, so agents and backends interleave in time.
CREATE TABLE exp_v0.runs (
    run_id          TEXT PRIMARY KEY CHECK (run_id ~ '^run-[0-9a-f]{16}$'),
    config_id       TEXT NOT NULL REFERENCES exp_v0.experiments,
    position        INTEGER NOT NULL,
    agent_key       TEXT NOT NULL,
    request_id      TEXT NOT NULL,
    repeat_index    INTEGER NOT NULL,
    user_id         TEXT NOT NULL,
    turns_planned   INTEGER NOT NULL CHECK (turns_planned >= 1),
    request_meta    JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued', 'claimed', 'done', 'failed', 'stopped')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    claimed_by      TEXT,
    claimed_at      TIMESTAMPTZ,
    heartbeat_at    TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    last_status     TEXT,                       -- the last turn's status, or why it stopped
    last_session_id TEXT,
    UNIQUE (config_id, position),
    UNIQUE (config_id, agent_key, request_id, repeat_index),
    FOREIGN KEY (config_id, agent_key) REFERENCES exp_v0.experiment_agents
);
CREATE INDEX runs_claim_idx ON exp_v0.runs (config_id, status, position);

-- One attempt = one session on the backend (session id <run_id>-a<attempt>). A run gets a new
-- attempt only after an infrastructure failure.
CREATE TABLE exp_v0.attempts (
    session_id    TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL REFERENCES exp_v0.runs,
    attempt       INTEGER NOT NULL CHECK (attempt >= 1),
    runner_id     TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running', 'done', 'infra_error', 'failed', 'stopped')),
    error_class   TEXT,
    error_detail  TEXT,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at      TIMESTAMPTZ,
    UNIQUE (run_id, attempt)
);

-- One user message sent, and how the backend's turn ended. invocation_id points to the
-- turn's records in the backend schema (x_invocations, x_events).
CREATE TABLE exp_v0.attempt_turns (
    session_id     TEXT NOT NULL REFERENCES exp_v0.attempts,
    turn_no        INTEGER NOT NULL CHECK (turn_no >= 1),
    request_id     TEXT NOT NULL,               -- <session_id>:<turn_no>, idempotent
    message        TEXT NOT NULL,
    job_id         TEXT,
    invocation_id  TEXT,
    job_state      TEXT,
    status         TEXT,                        -- the backend's turn status
    status_reason  TEXT,
    steps          INTEGER,
    tool_calls     INTEGER,
    cost_usd       NUMERIC,
    http_status    INTEGER,
    error          TEXT,
    sent_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    PRIMARY KEY (session_id, turn_no)
);
