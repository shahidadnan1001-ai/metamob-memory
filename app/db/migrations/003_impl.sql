-- Implementation additions (not in LLD listings, required for it to run):
-- 1) FORCE RLS with only SELECT policies rejects every INSERT/UPDATE by metamob_app.
--    The write path commits under the committing principal's grants, checked by the same predicate.
CREATE OR REPLACE FUNCTION app_row_allowed(ws TEXT, row_scope TEXT, row_domain TEXT)
RETURNS BOOLEAN LANGUAGE sql STABLE AS $$
  SELECT ws = current_setting('app.workspace_id', true)
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_scopes', true), ','))
         OR row_scope = ANY(string_to_array(current_setting('app.allowed_scopes', true), ',')))
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_domains', true), ','))
         OR row_domain = ANY(string_to_array(current_setting('app.allowed_domains', true), ',')))
$$;

CREATE POLICY rls_chunks_insert    ON document_chunks FOR INSERT TO metamob_app WITH CHECK (app_row_allowed(workspace_id, scope, domain));
CREATE POLICY rls_chunks_update    ON document_chunks FOR UPDATE TO metamob_app USING (app_row_allowed(workspace_id, scope, domain)) WITH CHECK (app_row_allowed(workspace_id, scope, domain));
CREATE POLICY rls_metrics_insert   ON game_metrics    FOR INSERT TO metamob_app WITH CHECK (app_row_allowed(workspace_id, scope, domain));
CREATE POLICY rls_metrics_update   ON game_metrics    FOR UPDATE TO metamob_app USING (app_row_allowed(workspace_id, scope, domain)) WITH CHECK (app_row_allowed(workspace_id, scope, domain));
CREATE POLICY rls_goals_insert     ON goals           FOR INSERT TO metamob_app WITH CHECK (app_row_allowed(workspace_id, scope, domain));
CREATE POLICY rls_goals_update     ON goals           FOR UPDATE TO metamob_app USING (app_row_allowed(workspace_id, scope, domain)) WITH CHECK (app_row_allowed(workspace_id, scope, domain));
CREATE POLICY rls_decisions_insert ON decisions       FOR INSERT TO metamob_app WITH CHECK (app_row_allowed(workspace_id, scope, domain));
CREATE POLICY rls_decisions_update ON decisions       FOR UPDATE TO metamob_app USING (app_row_allowed(workspace_id, scope, domain)) WITH CHECK (app_row_allowed(workspace_id, scope, domain));

-- 2) Ingestion job tracking for POST /v1/ingest -> {job_id, status}.
CREATE TABLE ingestion_queue (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id  TEXT NOT NULL DEFAULT 'metamob',
    source        TEXT NOT NULL,
    raw_text      TEXT NOT NULL,
    meta          JSONB NOT NULL DEFAULT '{}'::jsonb,
    submitted_by  UUID REFERENCES principals(id),
    status        TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','processing','done','failed')),
    result        JSONB,
    error         TEXT,
    created_at    TIMESTAMPTZ DEFAULT now(),
    finished_at   TIMESTAMPTZ
);
GRANT SELECT, INSERT, UPDATE ON ingestion_queue TO metamob_app;

-- 3) Least privilege: the app role never deletes, and audit_log is append-only.
REVOKE UPDATE ON audit_log FROM metamob_app;
