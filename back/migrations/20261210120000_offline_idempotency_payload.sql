-- M9.2: offline order ledger can detect a replayed key with a different payload,
-- and records which installation produced the sale.
--
-- Additive and nullable: existing rows keep working (NULL fingerprint means the
-- legacy behaviour - replay is accepted without a payload comparison).
ALTER TABLE offline_order_idempotency
    ADD COLUMN IF NOT EXISTS payload_fingerprint VARCHAR(64),
    ADD COLUMN IF NOT EXISTS device_id VARCHAR(64),
    ADD COLUMN IF NOT EXISTS client_created_at TIMESTAMPTZ;
