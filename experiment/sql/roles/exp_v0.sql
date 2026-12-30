-- Role and grants for exp_v0, run once by the schema owner (neondb_owner) after
-- `exp_server migrate` created exp_v0. On Neon only with the owner's go.
--
-- The role is created with SQL, not in the Neon Console: Console roles are members of
-- neon_superuser (pg_read_all_data, pg_write_all_data: read, change and delete any table,
-- the agent's and the catalog's included), and neondb_owner cannot revoke that (decisions.md,
-- ucp_mcp_ro). After this file, the owner sets the password in the Neon SQL editor:
--   ALTER ROLE exp_rw PASSWORD '<choose a password>';
--
-- exp_rw  the experiment layer: SELECT, INSERT, UPDATE on exp_v0; no DELETE; no write to the
--         migration ledger. It reads nothing in the backend schemas: the runner talks to the
--         agent through its API only.

CREATE ROLE exp_rw LOGIN NOINHERIT;

REVOKE ALL ON SCHEMA exp_v0 FROM PUBLIC;
GRANT USAGE ON SCHEMA exp_v0 TO exp_rw;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA exp_v0 TO exp_rw;
REVOKE INSERT, UPDATE ON exp_v0.schema_migrations FROM exp_rw;
REVOKE INSERT, UPDATE ON exp_v0.x_runs FROM exp_rw;  -- a view: read only

-- Check (expected: exp_rw has no DELETE, no membership, no CREATEROLE or CREATEDB):
-- SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants
-- WHERE table_schema = 'exp_v0' AND grantee = 'exp_rw' ORDER BY 1, 2, 3;
-- SELECT rolcreaterole, rolcreatedb, (SELECT count(*) FROM pg_auth_members m
--   WHERE m.member = r.oid) AS memberships FROM pg_roles r WHERE rolname = 'exp_rw';
