-- Roles of the LangGraph agent backend, run once by the schema owner (neondb_owner) after
-- `agent_lc migrate` (which creates agent_lc_v0 and LangGraph's checkpoint tables). On Neon
-- only with your go (docs/agent_schema_move_plan.md, step 4).
--
-- agent_lc_rw  the backend's own role (API and worker): reads and writes agent_lc_v0, no
--              DELETE anywhere, no write to the migration ledger or the key caps.
-- exp_reader   the experiment layer's read access: SELECT on the x_* views only.
-- Password: replace the placeholder in the Neon SQL editor; never commit a real one.

CREATE ROLE agent_lc_rw LOGIN PASSWORD 'REPLACE_ME' NOINHERIT;
REVOKE ALL ON SCHEMA agent_lc_v0 FROM PUBLIC;
GRANT USAGE ON SCHEMA agent_lc_v0 TO agent_lc_rw;
-- Every table, LangGraph's checkpoints, checkpoint_blobs, checkpoint_writes and
-- checkpoint_migrations included. LangGraph deletes only in delete_thread and prune, which
-- this backend never calls, so its checkpoints are kept as written.
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA agent_lc_v0 TO agent_lc_rw;
REVOKE INSERT, UPDATE ON agent_lc_v0.schema_migrations, agent_lc_v0.api_keys,
    agent_lc_v0.checkpoint_migrations FROM agent_lc_rw;
ALTER ROLE agent_lc_rw SET statement_timeout = '60s';

-- The experiment layer's reader (it may exist already from agent_v0; then skip the CREATE).
DO $$ BEGIN
    CREATE ROLE exp_reader NOLOGIN;
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
GRANT USAGE ON SCHEMA agent_lc_v0 TO exp_reader;
GRANT SELECT ON agent_lc_v0.x_sessions, agent_lc_v0.x_invocations, agent_lc_v0.x_events,
    agent_lc_v0.x_model_calls, agent_lc_v0.x_tool_calls, agent_lc_v0.x_agent_messages,
    agent_lc_v0.x_raw_payloads, agent_lc_v0.x_spend TO exp_reader;

-- Check (expected: agent_lc_rw has no DELETE anywhere; exp_reader reads views only):
-- SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants
-- WHERE table_schema = 'agent_lc_v0' AND grantee IN ('agent_lc_rw', 'exp_reader')
-- ORDER BY 1, 2, 3;
