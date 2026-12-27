-- Apply explicitly in a single transaction. Never part of startup.
SET LOCAL lock_timeout = '2s';
SET LOCAL search_path = pg_catalog, pg_temp;
CREATE SCHEMA IF NOT EXISTS plexintel_analytics;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_namespace WHERE nspname = 'plexintel_analytics'
            AND nspowner = current_user::regrole
    ) THEN
        RAISE EXCEPTION 'Unexpected analytics schema owner';
    END IF;
END $$;
REVOKE ALL ON SCHEMA plexintel_analytics FROM PUBLIC;

CREATE TABLE IF NOT EXISTS plexintel_analytics.viewer_link (
    server_id uuid NOT NULL,
    account_id uuid NOT NULL,
    machine_id text NOT NULL,
    external_id text NOT NULL,
    global_id text,
    identity_id uuid NOT NULL,
    local_id integer REFERENCES public.users(user_id) ON DELETE SET NULL,
    status text NOT NULL CHECK (status IN
        ('verified','unresolved','ambiguous','inactive','changed','revoked')),
    provenance text NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    verified_at timestamptz,
    PRIMARY KEY (server_id, account_id)
);
CREATE TABLE IF NOT EXISTS plexintel_analytics.viewer_change (
    change_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    server_id uuid NOT NULL,
    account_id uuid NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    before_state jsonb,
    after_state jsonb NOT NULL
);
-- One operational checkpoint per bound server. No viewer data or error text.
CREATE TABLE IF NOT EXISTS plexintel_analytics.viewer_refresh (
    server_id uuid PRIMARY KEY,
    run_id bigint NOT NULL,
    state text NOT NULL CHECK (state IN ('running','failed','success')),
    attempts integer NOT NULL CHECK (attempts > 0),
    attempted_at timestamptz NOT NULL,
    succeeded_at timestamptz,
    counts jsonb
);

CREATE OR REPLACE FUNCTION plexintel_analytics.protect_changes()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    RAISE EXCEPTION 'Viewer audit history is append-only';
END $$;
CREATE OR REPLACE TRIGGER viewer_changes_immutable
    BEFORE DELETE OR UPDATE OR TRUNCATE ON plexintel_analytics.viewer_change
    FOR EACH STATEMENT EXECUTE FUNCTION plexintel_analytics.protect_changes();
REVOKE ALL ON FUNCTION plexintel_analytics.protect_changes() FROM PUBLIC;
REVOKE ALL ON TABLE plexintel_analytics.viewer_link, plexintel_analytics.viewer_change,
    plexintel_analytics.viewer_refresh FROM PUBLIC;
DO $$
BEGIN
    EXECUTE format('REVOKE ALL ON SEQUENCE %s FROM PUBLIC',
        pg_get_serial_sequence('plexintel_analytics.viewer_change','change_id')::regclass);
END $$;
