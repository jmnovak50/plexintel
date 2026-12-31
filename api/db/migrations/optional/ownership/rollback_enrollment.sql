-- Phase C only. Disable the route and drain enrollment sessions first.
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path = pg_catalog, pg_temp;
SET LOCAL ROLE plexintel_ownership_owner;
REVOKE USAGE ON SCHEMA plexintel_ownership FROM plexintel_enrollment;
REVOKE EXECUTE ON FUNCTION plexintel_ownership.submit_enrollment(text,bytea) FROM plexintel_enrollment;
DROP FUNCTION plexintel_ownership.submit_enrollment(text,bytea);
DROP TABLE plexintel_ownership.enrollment_config;
RESET ROLE;
REVOKE SELECT ON plexintel_analytics.viewer_link, plexintel_analytics.viewer_change,
    plexintel_analytics.viewer_refresh FROM plexintel_ownership_owner;
REVOKE SELECT (user_id,username,friendly_name) ON public.users FROM plexintel_ownership_owner;
REVOKE USAGE ON SCHEMA plexintel_analytics, public FROM plexintel_ownership_owner;
