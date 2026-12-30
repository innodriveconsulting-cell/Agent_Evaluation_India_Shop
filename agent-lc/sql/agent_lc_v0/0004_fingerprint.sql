-- Harness fingerprint of each model call (Phase 2d): what the harness actually sent, derived
-- from the raw request body (agent_server.fingerprint). NULL for calls recorded before it.
ALTER TABLE agent_lc_v0.model_calls ADD COLUMN fingerprint JSONB;

CREATE OR REPLACE VIEW agent_lc_v0.x_model_calls AS
SELECT session_id, seq, invocation_id, turn_no, step_no, provider, key_label,
    requested_model_id, returned_model_id, params, effort_applied, input_tokens,
    cached_input_tokens, output_tokens, reasoning_tokens, context_tokens, context_estimate,
    context_share, cost_usd, price_table_sha256, latency_ms, ttft_ms, retries, status,
    error_class, finish_reason, provider_finish_reason, reasoning_kind, reasoning_chars, ts,
    fingerprint
FROM agent_lc_v0.model_calls;
