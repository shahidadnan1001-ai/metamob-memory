-- LLD Listing 4 (verbatim policies). Role creation wrapped in DO for idempotency;
-- the real password is set by migrate.py from APP_DATABASE_URL.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metamob_app') THEN
    CREATE ROLE metamob_app LOGIN PASSWORD 'replace_in_env';
  END IF;
END $$;
GRANT USAGE ON SCHEMA public TO metamob_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO metamob_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO metamob_app;

ALTER TABLE document_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_chunks FORCE ROW LEVEL SECURITY;
ALTER TABLE game_metrics ENABLE ROW LEVEL SECURITY;
ALTER TABLE game_metrics FORCE ROW LEVEL SECURITY;
ALTER TABLE goals ENABLE ROW LEVEL SECURITY;
ALTER TABLE goals FORCE ROW LEVEL SECURITY;
ALTER TABLE decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE decisions FORCE ROW LEVEL SECURITY;

CREATE POLICY rls_chunks_select ON document_chunks FOR SELECT TO metamob_app USING (
    workspace_id = current_setting('app.workspace_id', true)
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_scopes', true), ','))
         OR scope = ANY(string_to_array(current_setting('app.allowed_scopes', true), ',')))
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_domains', true), ','))
         OR domain = ANY(string_to_array(current_setting('app.allowed_domains', true), ',')))
);
CREATE POLICY rls_metrics_select ON game_metrics FOR SELECT TO metamob_app USING (
    workspace_id = current_setting('app.workspace_id', true)
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_scopes', true), ','))
         OR scope = ANY(string_to_array(current_setting('app.allowed_scopes', true), ',')))
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_domains', true), ','))
         OR domain = ANY(string_to_array(current_setting('app.allowed_domains', true), ',')))
);
CREATE POLICY rls_goals_select ON goals FOR SELECT TO metamob_app USING (
    workspace_id = current_setting('app.workspace_id', true)
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_scopes', true), ','))
         OR scope = ANY(string_to_array(current_setting('app.allowed_scopes', true), ',')))
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_domains', true), ','))
         OR domain = ANY(string_to_array(current_setting('app.allowed_domains', true), ',')))
);
CREATE POLICY rls_decisions_select ON decisions FOR SELECT TO metamob_app USING (
    workspace_id = current_setting('app.workspace_id', true)
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_scopes', true), ','))
         OR scope = ANY(string_to_array(current_setting('app.allowed_scopes', true), ',')))
    AND ('*' = ANY(string_to_array(current_setting('app.allowed_domains', true), ','))
         OR domain = ANY(string_to_array(current_setting('app.allowed_domains', true), ',')))
);
