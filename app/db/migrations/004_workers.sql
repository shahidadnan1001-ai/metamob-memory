-- Real consumers for the Transactional Inbox / Outbox (app/workers/).
-- inbox_events: claimed with FOR UPDATE SKIP LOCKED, stale claims recovered, transient
-- failures retried with backoff. `trust` is written only by trusted connector code (the
-- GitHub webhook); POST /v1/ingest has no way to set it.
ALTER TABLE inbox_events
    ADD COLUMN trust           JSONB,
    ADD COLUMN attempts        INT NOT NULL DEFAULT 0,
    ADD COLUMN claimed_at      TIMESTAMPTZ,
    ADD COLUMN next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now();

CREATE INDEX idx_inbox_ready      ON inbox_events (next_attempt_at) WHERE status = 'queued';
CREATE INDEX idx_inbox_processing ON inbox_events (claimed_at)      WHERE status = 'processing';
CREATE INDEX idx_outbox_pending   ON outbox_events (id)             WHERE processed_at IS NULL;
