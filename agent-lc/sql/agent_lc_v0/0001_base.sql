-- agent_lc_v0: the native agent backend's own schema (docs/agent_experiment_split.md, section 5).
--
-- Rules
--   Writer     only the agent backend (role agent_rw, sql/roles/agent_rw.sql) writes here.
--   Readers    the experiment layer reads the x_* views (0002) and nothing else.
--   Owner      neondb_owner owns the schema and applies migrations; no GRANT here.
--   Deletes    none: no role may delete (design O7); events and raw payloads are never
--              updated.
--   Statuses   TEXT, validated in code. Times are timestamptz.
-- The migrate runner creates the schema and its ledger (schema_migrations) first.

-- Callers of the API. Only the sha256 of a caller key is stored; the key is shown once.
CREATE TABLE agent_lc_v0.callers (
    caller_id    TEXT PRIMARY KEY CHECK (caller_id ~ '^[a-z0-9][a-z0-9_-]{1,63}$'),
    key_sha256   TEXT NOT NULL UNIQUE CHECK (key_sha256 ~ '^[0-9a-f]{64}$'),
    note         TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at   TIMESTAMPTZ
);

-- Agent profiles, append only: one row per profile version, keyed by its hash.
CREATE TABLE agent_lc_v0.agent_profiles (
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
CREATE TABLE agent_lc_v0.api_keys (
    key_label    TEXT PRIMARY KEY CHECK (key_label ~ '^[A-Z][A-Z0-9_]{2,63}$'),
    provider     TEXT NOT NULL,
    cap_usd      NUMERIC NOT NULL CHECK (cap_usd > 0),
    stop_usd     NUMERIC NOT NULL CHECK (stop_usd > 0),
    counts_from  TIMESTAMPTZ NOT NULL,      -- the cut-over date: calls before it do not count
    note         TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (stop_usd <= cap_usd)
);

-- One conversation of one user with one app, pinned to one profile.
CREATE TABLE agent_lc_v0.sessions (
    session_id   TEXT PRIMARY KEY CHECK (session_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
    caller_id    TEXT NOT NULL REFERENCES agent_lc_v0.callers,
    app          TEXT NOT NULL,
    user_id      TEXT NOT NULL CHECK (user_id ~ '^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$'),
    profile_hash TEXT NOT NULL REFERENCES agent_lc_v0.agent_profiles,
    state        JSONB NOT NULL DEFAULT '{}'::jsonb,
    manifest     JSONB NOT NULL,
    next_seq     INTEGER NOT NULL DEFAULT 0 CHECK (next_seq >= 0),  -- next event seq
    turns        INTEGER NOT NULL DEFAULT 0 CHECK (turns >= 0),     -- invocations created
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX sessions_user_idx ON agent_lc_v0.sessions (caller_id, app, user_id, created_at);

-- One user message and all the agent does about it (one turn).
CREATE TABLE agent_lc_v0.invocations (
    invocation_id TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL REFERENCES agent_lc_v0.sessions,
    turn_no       INTEGER NOT NULL CHECK (turn_no >= 1),
    status        TEXT,                     -- NULL until the turn ends (design 3.7)
    status_reason TEXT,
    last_finish_reason TEXT,                -- normalised finish reason of the last call (3.2)
    in_context    BOOLEAN,                  -- enters later contexts; false for failed turns
    run_options   JSONB NOT NULL DEFAULT '{}'::jsonb,
    steps         INTEGER NOT NULL DEFAULT 0 CHECK (steps >= 0),
    context_peak_tokens INTEGER,            -- largest context sent in the turn (3.8)
    started_at    TIMESTAMPTZ,
    ended_at      TIMESTAMPTZ,
    UNIQUE (session_id, turn_no)
);

-- The turn queue (design 3.11). One row per POST /run. The message waits here until the
-- turn starts; the worker then writes it as the user_message event.
CREATE TABLE agent_lc_v0.turn_jobs (
    job_id        TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL REFERENCES agent_lc_v0.sessions,
    invocation_id TEXT NOT NULL UNIQUE REFERENCES agent_lc_v0.invocations,
    caller_id     TEXT NOT NULL REFERENCES agent_lc_v0.callers,
    request_id    TEXT CHECK (request_id ~ '^[A-Za-z0-9][A-Za-z0-9._:@-]{0,159}$'),
    message       JSONB NOT NULL,           -- the canonical user message
    provider      TEXT NOT NULL,
    model         TEXT NOT NULL,
    key_label     TEXT,                     -- NULL for keyless providers (fake)
    max_calls     INTEGER NOT NULL CHECK (max_calls >= 1),  -- reserve basis for the key cap
    queued_behind TEXT REFERENCES agent_lc_v0.turn_jobs,       -- the job of the same session it waits for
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
    ON agent_lc_v0.turn_jobs (session_id) WHERE status = 'claimed';
CREATE INDEX turn_jobs_queued_idx ON agent_lc_v0.turn_jobs (created_at) WHERE status = 'queued';
CREATE INDEX turn_jobs_session_idx ON agent_lc_v0.turn_jobs (session_id, created_at);

-- Exact request and response bodies, stored before parsing (as obs_v1).
CREATE TABLE agent_lc_v0.raw_payloads (
    ref          TEXT PRIMARY KEY,          -- raw:<session_id>:<sha256>
    session_id   TEXT NOT NULL,
    sha256       TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    source       TEXT NOT NULL,
    content_type TEXT NOT NULL,
    encoding     TEXT NOT NULL CHECK (encoding IN ('utf-8', 'base64')),
    body         TEXT NOT NULL,
    stored_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Source of truth: one row per event, append only.
CREATE TABLE agent_lc_v0.events (
    session_id    TEXT NOT NULL REFERENCES agent_lc_v0.sessions,
    seq           INTEGER NOT NULL CHECK (seq >= 0),
    event_id      TEXT NOT NULL UNIQUE,     -- <session_id>:<seq, 6 digits>
    invocation_id TEXT REFERENCES agent_lc_v0.invocations,
    turn_no       INTEGER NOT NULL CHECK (turn_no >= 0),
    step_no       INTEGER NOT NULL CHECK (step_no >= 0),
    author        TEXT NOT NULL CHECK (author IN ('user', 'agent', 'tool', 'system')),
    type          TEXT NOT NULL,
    ts            TIMESTAMPTZ NOT NULL,
    payload       JSONB NOT NULL,
    raw_ref       TEXT REFERENCES agent_lc_v0.raw_payloads,
    content_sha256 TEXT NOT NULL,           -- detects a conflicting rewrite of the same seq
    PRIMARY KEY (session_id, seq)
);
CREATE INDEX events_invocation_idx ON agent_lc_v0.events (invocation_id, seq);

-- Projections, derived from each event in the same transaction; can be rebuilt from events.
CREATE TABLE agent_lc_v0.model_calls (
    session_id          TEXT NOT NULL,
    seq                 INTEGER NOT NULL,
    invocation_id       TEXT NOT NULL REFERENCES agent_lc_v0.invocations,
    turn_no             INTEGER NOT NULL,
    step_no             INTEGER NOT NULL,
    provider            TEXT NOT NULL,
    key_label           TEXT,
    requested_model_id  TEXT NOT NULL,
    returned_model_id   TEXT,
    params              JSONB NOT NULL,
    effort_applied      TEXT,               -- when the provider echoes it, else NULL
    input_tokens        INTEGER,
    cached_input_tokens INTEGER,
    output_tokens       INTEGER,
    reasoning_tokens    INTEGER,
    context_tokens      INTEGER,            -- input tokens as the provider counted them
    context_estimate    INTEGER,            -- the engine's estimate before the call (3.8)
    context_share       DOUBLE PRECISION,
    cost_usd            NUMERIC,            -- NULL when the price is unknown
    price_table_sha256  TEXT,
    latency_ms          DOUBLE PRECISION,
    ttft_ms             DOUBLE PRECISION,
    retries             INTEGER NOT NULL DEFAULT 0,
    status              TEXT NOT NULL,
    error_class         TEXT,
    finish_reason       TEXT,               -- normalised (3.2)
    provider_finish_reason TEXT,            -- the provider's value, verbatim
    reasoning_kind      TEXT,               -- observed: full, summary, opaque or none (3.5)
    reasoning_chars     INTEGER,
    raw_request_ref     TEXT,
    raw_response_ref    TEXT,
    ts                  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (session_id, seq),
    FOREIGN KEY (session_id, seq) REFERENCES agent_lc_v0.events
);
CREATE INDEX model_calls_key_idx ON agent_lc_v0.model_calls (key_label, ts);

CREATE TABLE agent_lc_v0.tool_calls (
    session_id    TEXT NOT NULL,
    call_id       TEXT NOT NULL,
    invocation_id TEXT NOT NULL REFERENCES agent_lc_v0.invocations,
    call_seq      INTEGER NOT NULL,
    result_seq    INTEGER,
    turn_no       INTEGER NOT NULL,
    step_no       INTEGER NOT NULL,
    batch_index   INTEGER NOT NULL,
    batch_size    INTEGER NOT NULL,
    tool_name     TEXT NOT NULL,
    source        TEXT NOT NULL CHECK (source IN ('mcp', 'agent')),
    arguments     JSONB NOT NULL,
    result        JSONB,
    is_error      BOOLEAN,
    reject_reason TEXT,                     -- unknown_tool, unparseable_arguments, invalid_arguments
    latency_ms    DOUBLE PRECISION,
    result_raw_ref TEXT,
    ts            TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (session_id, call_id)
);

CREATE TABLE agent_lc_v0.agent_messages (
    session_id    TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    invocation_id TEXT NOT NULL REFERENCES agent_lc_v0.invocations,
    turn_no       INTEGER NOT NULL,
    text          TEXT NOT NULL,
    ts            TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (session_id, seq),
    FOREIGN KEY (session_id, seq) REFERENCES agent_lc_v0.events
);
