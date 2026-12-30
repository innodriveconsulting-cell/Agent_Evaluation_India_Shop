-- Grants on agent_lc_v1 for the existing roles (created for agent_lc_v0 by agent_lc_rw.sql),
-- run once by the schema owner (neondb_owner) after `agent_lc migrate` created agent_lc_v1
-- and LangGraph's checkpoint tables in it. On Neon only with the owner's go.
--
-- agent_lc_rw  the backend (API and worker): SELECT, INSERT, UPDATE; no DELETE anywhere; no
--              write to the migration ledger, the key caps or LangGraph's migration table.
-- exp_reader   the experiment layer: SELECT on the x_* views only.

REVOKE ALL ON SCHEMA agent_lc_v1 FROM PUBLIC;
GRANT USAGE ON SCHEMA agent_lc_v1 TO agent_lc_rw;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA agent_lc_v1 TO agent_lc_rw;
REVOKE INSERT, UPDATE ON agent_lc_v1.schema_migrations, agent_lc_v1.api_keys,
    agent_lc_v1.checkpoint_migrations FROM agent_lc_rw;

GRANT USAGE ON SCHEMA agent_lc_v1 TO exp_reader;
GRANT SELECT ON agent_lc_v1.x_sessions, agent_lc_v1.x_invocations, agent_lc_v1.x_events,
    agent_lc_v1.x_raw_payloads, agent_lc_v1.x_spend TO exp_reader;

-- Check (expected: agent_lc_rw has no DELETE; exp_reader reads views only):
-- SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants
-- WHERE table_schema = 'agent_lc_v1' AND grantee IN ('agent_lc_rw', 'exp_reader')
-- ORDER BY 1, 2, 3;
