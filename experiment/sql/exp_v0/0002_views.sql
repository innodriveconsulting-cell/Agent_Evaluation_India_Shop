-- exp_v0 views (2026-11-03): read-only joins of the registry tables, nothing stored twice.
--
-- x_runs  one row per run, the entry point for analysis: which agent and request, the session
--         of the last attempt (the one to analyse; earlier attempts ended in an infrastructure
--         failure), every session the run used, the invocation id and status of each turn in
--         order, cost, and the backend schema that holds the records. `exp_server runs`
--         exports this view as CSV.

CREATE VIEW exp_v0.x_runs AS
SELECT r.config_id,
       r.run_id,
       r.position,
       r.agent_key,
       a.backend,
       a.records_schema,
       a.app,
       a.version,
       a.profile_hash,
       r.request_id,
       r.repeat_index,
       r.user_id,
       r.status,
       r.last_status,
       r.attempts,
       r.last_session_id AS session_id,
       (SELECT string_agg(x.session_id, ';' ORDER BY x.attempt)
          FROM exp_v0.attempts x WHERE x.run_id = r.run_id) AS all_session_ids,
       r.turns_planned,
       (SELECT count(*) FROM exp_v0.attempt_turns t
          WHERE t.session_id = r.last_session_id AND t.finished_at IS NOT NULL) AS turns_sent,
       (SELECT string_agg(coalesce(t.invocation_id, ''), ';' ORDER BY t.turn_no)
          FROM exp_v0.attempt_turns t WHERE t.session_id = r.last_session_id) AS invocation_ids,
       (SELECT string_agg(coalesce(t.status, t.error, 'unfinished'), ';' ORDER BY t.turn_no)
          FROM exp_v0.attempt_turns t WHERE t.session_id = r.last_session_id) AS turn_statuses,
       (SELECT sum(t.cost_usd) FROM exp_v0.attempt_turns t
          WHERE t.session_id = r.last_session_id) AS cost_usd,
       (SELECT sum(t.cost_usd) FROM exp_v0.attempt_turns t
          JOIN exp_v0.attempts x USING (session_id) WHERE x.run_id = r.run_id)
          AS cost_usd_all_attempts,
       r.finished_at,
       r.request_meta
FROM exp_v0.runs r
JOIN exp_v0.experiment_agents a USING (config_id, agent_key);
