-- agent_lc_v1: the LangChain backend's schema for agent-contract@2 (slim recording, 2026-11-02).
--
-- What is stored, each item once: the session and its manifest (versions); one row per turn
-- (status and totals); the trajectory (events, one per step, in order); the exact raw bodies
-- of every model request and response and every tool result. Nothing derived from a raw body
-- is stored again (no model_calls, tool_calls or agent_messages tables, no reasoning copies):
-- the experiment layer reads the raw bodies. LangGraph's checkpointer creates its own tables
-- here (agent_lc migrate); they hold the agent's conversation state, not analysis data.
--
-- Rules
--   Writer     only the backend (role agent_lc_rw) writes here; the owner writes api_keys.
--   Readers    the experiment layer reads the x_* views (0002) and nothing else.
--   Owner      neondb_owner owns the schema and applies migrations; no GRANT here.
--   Deletes    none: no role may delete; events and raw payloads are never updated.
-- The migrate runner creates the schema and its ledger (schema_migrations) first.

-- Callers of the API. Only the sha256 of a caller key is stored; the key is shown once.
CREATE TABLE agent_lc_v1.callers (
    caller_id    TEXT PRIMARY KEY CHECK (caller_id ~ '^[a-z0-9][a-z0-9_-]{1,63}$'),
    key_sha256   TEXT NOT NULL UNIQUE CHECK (key_sha256 ~ '^[0-9a-f]{64}$'),
    note         TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at   TIMESTAMPTZ
);

-- Agent profiles, append only: one row per profile version, keyed by its hash.
CREATE TABLE agent_lc_v1.agent_profiles (
    profile_hash   TEXT PRIMARY KEY CHECK (profile_hash ~ '^prof-[0-9a-f]{16}$'),
    app            TEXT NOT NULL,
    version        TEXT NOT NULL,
    profile        JSONB NOT NULL,          -- canonical, defaults filled in
    registry_entry JSONB NOT NULL,          -- behaviour fields of the model's registry entry
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (app, version)
);

-- Provider API key caps. key_label is the NAME of the environment variable that holds the
-- key (for example OPENAI_API_KEY), never a key. Rows are written by the owner.
CREATE TABLE agent_lc_v1.api_keys (
    key_label    TEXT PRIMARY KEY CHECK (key_label ~ '^[A-Z][A-Z0-9_]{2,63}$'),
    provider     TEXT NOT NULL,
    cap_usd      NUMERIC NOT NULL CHECK (cap_usd > 0),
    stop_usd     NUMERIC NOT NULL CHECK (stop_usd > 0),
    counts_from  TIMESTAMPTZ NOT NULL,      -- calls before it do not count
    note         TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (stop_usd <= cap_usd)
);

-- One conversation of one user with one app, pinned to one profile.
CREATE TABLE agent_lc_v1.sessions (
    session_id   TEXT PRIMARY KEY CHECK (session_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
    caller_id    TEXT NOT NULL REFERENCES agent_lc_v1.callers,
    app          TEXT NOT NULL,
    user_id      TEXT NOT NULL CHECK (user_id ~ '^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$'),
    profile_hash TEXT NOT NULL REFERENCES agent_lc_v1.agent_profiles,
    state        JSONB NOT NULL DEFAULT '{}'::jsonb,
    manifest     JSONB NOT NULL,            -- the versions the session runs on
    next_seq     INTEGER NOT NULL DEFAULT 0 CHECK (next_seq >= 0),  -- next event seq
    turns        INTEGER NOT NULL DEFAULT 0 CHECK (turns >= 0),     -- invocations created
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX sessions_user_idx ON agent_lc_v1.sessions (caller_id, app, user_id, created_at);

-- One user message and all the agent does about it (one turn), with its totals.
CREATE TABLE agent_lc_v1.invocations (
    invocation_id TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL REFERENCES agent_lc_v1.sessions,
    turn_no       INTEGER NOT NULL CHECK (turn_no >= 1),
    status        TEXT,                     -- NULL until the turn ends
    status_reason TEXT,
    last_finish_reason TEXT,
    run_options   JSONB NOT NULL DEFAULT '{}'::jsonb,
    steps         INTEGER NOT NULL DEFAULT 0 CHECK (steps >= 0),       -- model calls
    tool_calls    INTEGER NOT NULL DEFAULT 0 CHECK (tool_calls >= 0),
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd      NUMERIC,                  -- NULL when a call had no known price
    started_at    TIMESTAMPTZ,
    ended_at      TIMESTAMPTZ,
    UNIQUE (session_id, turn_no)
);

-- The turn queue. One row per POST /run. The message waits here until the turn starts; the
-- worker then writes it as the user_message event.
CREATE TABLE agent_lc_v1.turn_jobs (
    job_id        TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL REFERENCES agent_lc_v1.sessions,
    invocation_id TEXT NOT NULL UNIQUE REFERENCES agent_lc_v1.invocations,
    caller_id     TEXT NOT NULL REFERENCES agent_lc_v1.callers,
    request_id    TEXT CHECK (request_id ~ '^[A-Za-z0-9][A-Za-z0-9._:@-]{0,159}$'),
    message       JSONB NOT NULL,           -- the canonical user message
    provider      TEXT NOT NULL,
    model         TEXT NOT NULL,
    key_label     TEXT,
    max_calls     INTEGER NOT NULL CHECK (max_calls >= 1),  -- reserve basis for the key cap
    queued_behind TEXT REFERENCES agent_lc_v1.turn_jobs,       -- the job of the same session it waits for
    status        TEXT NOT NULL DEFAULT 'queued',           -- queued, claimed, done, failed
    result_status TEXT,                     -- the invocation's status once finished
    retryable     BOOLEAN NOT NULL DEFAULT false,
    claimed_by    TEXT,
    claimed_at    TIMESTAMPTZ,
    heartbeat_at  TIMESTAMPTZ,
    finished_at   TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (caller_id, request_id)
);
-- At most one claimed turn per session: turns of a session run one at a time, in order.
CREATE UNIQUE INDEX turn_jobs_one_claim_per_session
    ON agent_lc_v1.turn_jobs (session_id) WHERE status = 'claimed';
CREATE INDEX turn_jobs_queued_idx ON agent_lc_v1.turn_jobs (created_at) WHERE status = 'queued';
CREATE INDEX turn_jobs_session_idx ON agent_lc_v1.turn_jobs (session_id, created_at);

-- Exact request and response bodies and tool results, stored before parsing. Bodies of
-- 1 KB or more are gzip (level 6, no timestamp) in base64; sha256 and raw_bytes are those
-- of the original bytes, so the exact body is recoverable and checkable. Keyed by content:
-- the same body in a session is stored once.
CREATE TABLE agent_lc_v1.raw_payloads (
    ref          TEXT PRIMARY KEY,          -- raw:<session_id>:<sha256>
    session_id   TEXT NOT NULL,
    sha256       TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    source       TEXT NOT NULL,             -- the provider, or the tool name
    content_type TEXT NOT NULL,
    encoding     TEXT NOT NULL CHECK (encoding IN ('utf-8', 'base64', 'gzip+base64')),
    body         TEXT NOT NULL,
    raw_bytes    INTEGER CHECK (raw_bytes >= 0),
    stored_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The trajectory: one row per step, append only, in order (seq).
CREATE TABLE agent_lc_v1.events (
    session_id    TEXT NOT NULL REFERENCES agent_lc_v1.sessions,
    seq           INTEGER NOT NULL CHECK (seq >= 0),
    event_id      TEXT NOT NULL UNIQUE,     -- <session_id>:<seq, 6 digits>
    invocation_id TEXT REFERENCES agent_lc_v1.invocations,
    turn_no       INTEGER NOT NULL CHECK (turn_no >= 0),
    step_no       INTEGER NOT NULL CHECK (step_no >= 0),
    author        TEXT NOT NULL CHECK (author IN ('user', 'agent', 'tool', 'system')),
    type          TEXT NOT NULL,
    ts            TIMESTAMPTZ NOT NULL,
    payload       JSONB NOT NULL,
    raw_ref       TEXT REFERENCES agent_lc_v1.raw_payloads,
    content_sha256 TEXT NOT NULL,           -- detects a conflicting rewrite of the same seq
    PRIMARY KEY (session_id, seq)
);
CREATE INDEX events_invocation_idx ON agent_lc_v1.events (invocation_id, seq);
-- The spend cap sums model call costs per key from here.
CREATE INDEX events_model_call_key_idx ON agent_lc_v1.events ((payload->>'key_label'), ts)
    WHERE type = 'model_call';
