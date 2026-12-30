-- agent_lc_v1 read views: the read interface of agent-contract@2. The experiment layer gets
-- SELECT on these views and on nothing else in agent_lc_v1, so they run with the owner's
-- rights and show only what is listed here. A column change is a new view version.

CREATE VIEW agent_lc_v1.x_sessions AS
SELECT s.session_id, s.caller_id, s.app, s.user_id, s.profile_hash, p.version AS profile_version,
    p.profile, s.manifest, s.created_at, s.turns,
    (SELECT i.status FROM agent_lc_v1.invocations i WHERE i.session_id = s.session_id
     ORDER BY i.turn_no DESC LIMIT 1) AS last_status
FROM agent_lc_v1.sessions s JOIN agent_lc_v1.agent_profiles p USING (profile_hash);

CREATE VIEW agent_lc_v1.x_invocations AS
SELECT invocation_id, session_id, turn_no, status, status_reason, last_finish_reason,
    run_options, steps, tool_calls, input_tokens, output_tokens, reasoning_tokens, cost_usd,
    started_at, ended_at
FROM agent_lc_v1.invocations;

-- The trajectory, in order. Content is in the raw bodies: raw_ref for tool results,
-- payload raw_request_ref / raw_response_ref for model calls.
CREATE VIEW agent_lc_v1.x_events AS
SELECT session_id, seq, event_id, invocation_id, turn_no, step_no, author, type, ts, payload,
    raw_ref
FROM agent_lc_v1.events;

CREATE VIEW agent_lc_v1.x_raw_payloads AS
SELECT ref, session_id, sha256, source, content_type, encoding, body, raw_bytes, stored_at
FROM agent_lc_v1.raw_payloads;

CREATE VIEW agent_lc_v1.x_spend AS
SELECT (e.ts AT TIME ZONE 'UTC')::date AS day, e.payload->>'provider' AS provider,
    e.payload->>'key_label' AS key_label, s.app,
    count(*) AS calls,
    coalesce(sum((e.payload->'tokens'->>'input')::bigint), 0) AS input_tokens,
    coalesce(sum((e.payload->'tokens'->>'output')::bigint), 0) AS output_tokens,
    sum((e.payload->>'cost_usd')::numeric) AS cost_usd,
    count(*) FILTER (WHERE e.payload->>'status' = 'ok' AND e.payload->>'cost_usd' IS NULL)
        AS unpriced_calls
FROM agent_lc_v1.events e JOIN agent_lc_v1.sessions s USING (session_id)
WHERE e.type = 'model_call'
GROUP BY 1, 2, 3, 4;
