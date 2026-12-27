-- Run as the database operator in the same transaction as 001_viewers.
-- Provision these logins separately with private credentials and no memberships.
SET LOCAL search_path = pg_catalog, pg_temp;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_namespace WHERE nspname = 'plexintel_analytics'
                   AND nspowner = 'plexintel_viewer_owner'::regrole)
       OR EXISTS (SELECT FROM pg_roles r WHERE r.rolname IN
                  ('plexintel_viewer_reader','plexintel_viewer_writer','plexintel_viewer_owner')
                  AND (r.rolsuper OR r.rolbypassrls OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication
                       OR r.rolcanlogin = (r.rolname = 'plexintel_viewer_owner')
                       OR EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid))) THEN
        RAISE EXCEPTION 'Unexpected viewer ownership or privileges';
    END IF;
END $$;
GRANT USAGE ON SCHEMA public, plexintel_analytics TO plexintel_viewer_reader, plexintel_viewer_writer;
GRANT SELECT (user_id,username,friendly_name) ON public.users TO plexintel_viewer_reader;
GRANT SELECT ON plexintel_analytics.viewer_link TO plexintel_viewer_reader;
GRANT SELECT (run_id,delivery_type,status,schedule_key,completed_at) ON public.pipeline_runs
    TO plexintel_viewer_writer;
GRANT SELECT, INSERT, UPDATE ON plexintel_analytics.viewer_link, plexintel_analytics.viewer_refresh
    TO plexintel_viewer_writer;
GRANT INSERT (server_id,account_id,before_state,after_state) ON plexintel_analytics.viewer_change
    TO plexintel_viewer_writer;
