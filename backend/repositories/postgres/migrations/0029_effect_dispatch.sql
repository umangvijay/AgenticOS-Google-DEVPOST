ALTER TABLE pg_effects ADD COLUMN organization_id TEXT,
    ADD COLUMN operation_instance_id TEXT,
    ADD COLUMN connector_id TEXT,
    ADD COLUMN connector_revision TEXT,
    ADD COLUMN provider_idempotency_key TEXT,
    ADD COLUMN compensates_effect_id TEXT;

DROP INDEX idx_pg_effects_digest;
UPDATE pg_effects SET state = 'CANCELLED_BEFORE_DISPATCH' WHERE state = 'CANCELLED';
CREATE UNIQUE INDEX idx_pg_effects_digest
    ON pg_effects (owner_user_id, operation_name, request_digest)
    WHERE state <> 'CANCELLED_BEFORE_DISPATCH';
