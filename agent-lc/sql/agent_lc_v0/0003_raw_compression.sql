-- agent_lc_v0: raw payloads may be stored gzip-compressed (decision of the Phase 2b review,
-- option a; docs/agent_load_test_2b.md section 5).
--
-- A body of 1 KB or more is stored as gzip (level 6, no timestamp) encoded in base64, with
-- encoding 'gzip+base64'; raw_bytes is the size of the original body. ref and sha256 stay
-- those of the original bytes, so raw-first and idempotency are unchanged and the exact body
-- is recoverable (agent_server.rawdata.read_raw). Postgres has no built-in gunzip, so readers
-- decompress in code.

ALTER TABLE agent_lc_v0.raw_payloads DROP CONSTRAINT raw_payloads_encoding_check;
ALTER TABLE agent_lc_v0.raw_payloads ADD CONSTRAINT raw_payloads_encoding_check
    CHECK (encoding IN ('utf-8', 'base64', 'gzip+base64'));
ALTER TABLE agent_lc_v0.raw_payloads ADD COLUMN raw_bytes INTEGER CHECK (raw_bytes >= 0);

-- The read view gains raw_bytes as a last column (a compatible change: no column is removed
-- or renamed, so readers of agent-contract@1 keep working).
CREATE OR REPLACE VIEW agent_lc_v0.x_raw_payloads AS
SELECT ref, session_id, sha256, source, content_type, encoding, body, stored_at, raw_bytes
FROM agent_lc_v0.raw_payloads;
