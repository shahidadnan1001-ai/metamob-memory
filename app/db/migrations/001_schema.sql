-- LLD Listing 2 (verbatim), PostgreSQL 17 core schema
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Principals (Email-Based Humans and Delegated AI Agents)
CREATE TABLE principals (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    TEXT NOT NULL DEFAULT 'metamob',
    email           TEXT UNIQUE,
    password_hash   TEXT,
    display_name    TEXT NOT NULL,
    principal_type  TEXT NOT NULL CHECK (principal_type IN ('human', 'agent')),
    owner_id        UUID REFERENCES principals(id),
    role            TEXT NOT NULL,
    is_admin        BOOLEAN NOT NULL DEFAULT false,
    allowed_scopes  TEXT[] NOT NULL,
    allowed_domains TEXT[] NOT NULL,
    expires_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ DEFAULT now(),
    CHECK (
        (principal_type = 'human' AND email IS NOT NULL) OR
        (principal_type = 'agent' AND email IS NULL AND is_admin = false)
    )
);

-- 2. Versioned Document Chunks (Chunk-Level ACLs for Zero-Join RLS)
CREATE TABLE document_chunks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    TEXT NOT NULL DEFAULT 'metamob',
    doc_id          UUID NOT NULL,
    title           TEXT NOT NULL,
    content         TEXT NOT NULL,
    content_tsv     TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    embedding       VECTOR(1024),
    scope           TEXT NOT NULL,
    domain          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded')),
    supersedes_id   UUID REFERENCES document_chunks(id),
    version         INT NOT NULL DEFAULT 1,
    source_ref      TEXT,
    updated_at      TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX idx_chunks_hnsw ON document_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX idx_chunks_tsv  ON document_chunks USING gin (content_tsv);
CREATE INDEX idx_chunks_acl  ON document_chunks (workspace_id, scope, domain) WHERE status = 'active';

-- 3. Structured State: Game Metrics & Quarterly Goals
CREATE TABLE game_metrics (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    TEXT NOT NULL DEFAULT 'metamob',
    game_id         TEXT NOT NULL,
    period          TEXT NOT NULL,
    metric_name     TEXT NOT NULL,
    metric_value    NUMERIC NOT NULL,
    scope           TEXT NOT NULL,
    domain          TEXT NOT NULL,
    updated_at      TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE goals (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    TEXT NOT NULL DEFAULT 'metamob',
    quarter         TEXT NOT NULL,
    game_id         TEXT,
    target_desc     TEXT NOT NULL,
    target_value    NUMERIC,
    current_value   NUMERIC,
    scope           TEXT NOT NULL DEFAULT 'global',
    domain          TEXT NOT NULL DEFAULT 'goals',
    status          TEXT NOT NULL DEFAULT 'active'
);

-- 4. Decision Log (Structured ADRs)
CREATE TABLE decisions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    TEXT NOT NULL DEFAULT 'metamob',
    title           TEXT NOT NULL,
    decision        TEXT NOT NULL,
    rationale       TEXT NOT NULL,
    decided_by      TEXT NOT NULL,
    decided_at      TIMESTAMPTZ NOT NULL,
    scope           TEXT NOT NULL,
    domain          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded')),
    supersedes_id   UUID REFERENCES decisions(id),
    source_ref      TEXT
);

-- 5. Single Write Path: Approval Queue, Event Queue & Audit Log
CREATE TABLE approval_queue (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    TEXT NOT NULL DEFAULT 'metamob',
    target_table    TEXT NOT NULL,
    payload         JSONB NOT NULL,
    scope           TEXT NOT NULL,
    domain          TEXT NOT NULL,
    proposed_by     UUID REFERENCES principals(id),
    risk_level      TEXT NOT NULL CHECK (risk_level IN ('low', 'high')),
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    reviewed_by     UUID REFERENCES principals(id),
    created_at      TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE outbox_events (
    id              BIGSERIAL PRIMARY KEY,
    workspace_id    TEXT NOT NULL DEFAULT 'metamob',
    event_type      TEXT NOT NULL,
    payload         JSONB NOT NULL,
    processed_at    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE audit_log (
    id              BIGSERIAL PRIMARY KEY,
    workspace_id    TEXT NOT NULL DEFAULT 'metamob',
    principal_id    UUID NOT NULL,
    action          TEXT NOT NULL,
    query_text      TEXT,
    returned_ids    UUID[],
    policy_reason   TEXT,
    created_at      TIMESTAMPTZ DEFAULT now()
);
