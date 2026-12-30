-- agent_lc_v0 read views: the published read interface of the native backend (design 5.1,
-- decision O21). The experiment layer gets SELECT on these views and on nothing else in
-- agent_lc_v0, so they run with the owner's rights (plain views, not security_invoker) and
-- show only what is listed here. Column names are part of agent-contract@1: a change is a
-- new view version, never an edit of these.

CREATE VIEW agent_lc_v0.x_sessions AS
SELECT s.session_id, s.caller_id, s.app, s.user_id, s.profile_hash, p.version AS profile_version,
    p.profile, s.manifest, s.created_at, s.turns,
    (SELECT i.status FROM agent_lc_v0.invocations i WHERE i.session_id = s.session_id
     ORDER BY i.turn_no DESC LIMIT 1) AS last_status
FROM agent_lc_v0.sessions s JOIN agent_lc_v0.agent_profiles p USING (profile_hash);

CREATE VIEW agent_lc_v0.x_invocations AS
SELECT i.invocation_id, i.session_id, i.turn_no, i.status, i.status_reason,
    i.last_finish_reason, i.in_context, i.run_options, i.steps, i.context_peak_tokens,
    i.started_at, i.ended_at,
    coalesce(sum(m.input_tokens), 0) AS input_tokens,
    coalesce(sum(m.output_tokens), 0) AS output_tokens,
    coalesce(sum(m.reasoning_tokens), 0) AS reasoning_tokens,
    sum(m.cost_usd) AS cost_usd,
    count(m.seq) FILTER (WHERE m.status = 'ok' AND m.cost_usd IS NULL) AS unpriced_calls,
    coalesce(sum(m.latency_ms), 0) AS model_latency_ms
FROM agent_lc_v0.invocations i
LEFT JOIN agent_lc_v0.model_calls m USING (invocation_id)
GROUP BY i.invocation_id;

CREATE VIEW agent_lc_v0.x_events AS
SELECT session_id, seq, event_id, invocation_id, turn_no, step_no, author, type, ts, payload,
    raw_ref
FROM agent_lc_v0.events;

CREATE VIEW agent_lc_v0.x_model_calls AS
SELECT session_id, seq, invocation_id, turn_no, step_no, provider, key_label,
    requested_model_id, returned_model_id, params, effort_applied, input_tokens,
    cached_input_tokens, output_tokens, reasoning_tokens, context_tokens, context_estimate,
    context_share, cost_usd, price_table_sha256, latency_ms, ttft_ms, retries, status,
    error_class, finish_reason, provider_finish_reason, reasoning_kind, reasoning_chars, ts
FROM agent_lc_v0.model_calls;

CREATE VIEW agent_lc_v0.x_tool_calls AS
SELECT session_id, call_id, invocation_id, call_seq, result_seq, turn_no, step_no,
    batch_index, batch_size, tool_name, source, arguments, result, is_error, reject_reason,
    latency_ms, ts
FROM agent_lc_v0.tool_calls;

CREATE VIEW agent_lc_v0.x_agent_messages AS
SELECT session_id, seq, invocation_id, turn_no, text, ts FROM agent_lc_v0.agent_messages;

CREATE VIEW agent_lc_v0.x_raw_payloads AS
SELECT ref, session_id, sha256, source, content_type, encoding, body, stored_at
FROM agent_lc_v0.raw_payloads;

CREATE VIEW agent_lc_v0.x_spend AS
SELECT (m.ts AT TIME ZONE 'UTC')::date AS day, m.provider, m.key_label, s.app,
    count(*) AS calls,
    coalesce(sum(m.input_tokens), 0) AS input_tokens,
    coalesce(sum(m.output_tokens), 0) AS output_tokens,
    sum(m.cost_usd) AS cost_usd,
    count(*) FILTER (WHERE m.status = 'ok' AND m.cost_usd IS NULL) AS unpriced_calls
FROM agent_lc_v0.model_calls m JOIN agent_lc_v0.sessions s USING (session_id)
GROUP BY 1, 2, 3, 4;
