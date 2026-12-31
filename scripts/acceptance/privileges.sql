-- Disposable cluster only, after restoring public DDL under plexintel_schema_owner.
-- Operator reseeds an empty fixture for each run. No production application.
\set ON_ERROR_STOP on
BEGIN;
DO $$
BEGIN
 IF current_database() <> 'fixture' OR current_user <> 'testowner'
    OR current_setting('listen_addresses') <> '' OR current_setting('port') <> '5432'
    OR current_setting('server_version_num')::int / 10000 <> 18 THEN
   RAISE EXCEPTION 'Expected private PostgreSQL 18 fixture';
 END IF;
END $$;
CREATE ROLE plexintel_runtime LOGIN NOINHERIT;
CREATE ROLE plexintel_jobs LOGIN NOINHERIT;
CREATE ROLE plexintel_viewer_owner NOLOGIN NOINHERIT;
CREATE ROLE plexintel_viewer_reader LOGIN NOINHERIT;
CREATE ROLE plexintel_viewer_writer LOGIN NOINHERIT;
CREATE ROLE plexintel_ownership_owner NOLOGIN NOINHERIT;
CREATE ROLE plexintel_enrollment LOGIN NOINHERIT;
CREATE ROLE plexintel_self_reader LOGIN NOINHERIT;
CREATE ROLE plexintel_session_writer NOLOGIN;
CREATE ROLE plexintel_session_ingest LOGIN INHERIT IN ROLE plexintel_session_writer;
CREATE ROLE plexintel_history_reader NOLOGIN;
REVOKE ALL ON DATABASE fixture FROM PUBLIC;
GRANT CONNECT ON DATABASE fixture TO plexintel_runtime, plexintel_jobs, plexintel_session_ingest,
    plexintel_viewer_reader, plexintel_viewer_writer, plexintel_enrollment, plexintel_self_reader;
GRANT TEMPORARY ON DATABASE fixture TO plexintel_jobs;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION public.enforce_watch_session_ip_policy() FROM PUBLIC;
GRANT SELECT ON watch_session_policy TO plexintel_session_writer;
GRANT SELECT, INSERT, UPDATE ON watch_sessions TO plexintel_session_writer;
GRANT SELECT, INSERT, DELETE ON watch_session_memberships TO plexintel_session_writer;
GRANT SELECT(watch_id,rating_key,username) ON watch_history TO plexintel_session_writer;
GRANT SELECT ON watch_history_playback_v TO plexintel_history_reader;
GRANT SELECT(actors,directors,engaged,episode_number,friendly_name,genres,media_duration,media_type,
  percent_complete,played_duration,rating,rating_key,season_number,show_title,summary,title,username,
  watch_id,watched_at,year) ON watch_history_enriched_v TO plexintel_history_reader;

-- Install the existing isolated interfaces with transient bootstrap grants.
GRANT CREATE ON DATABASE fixture TO plexintel_viewer_owner,plexintel_ownership_owner;
GRANT REFERENCES(user_id) ON public.users TO plexintel_viewer_owner,plexintel_ownership_owner;
SET LOCAL ROLE plexintel_viewer_owner;
\ir ../../api/db/migrations/optional/historical/001_viewers.sql
RESET ROLE;
\ir ../../api/db/migrations/optional/historical/002_access.sql
SET LOCAL ROLE plexintel_ownership_owner;
\ir ../../api/db/migrations/optional/ownership/001_ownership.sql
RESET ROLE;
REVOKE CREATE ON DATABASE fixture FROM plexintel_viewer_owner,plexintel_ownership_owner;
REVOKE REFERENCES(user_id) ON public.users FROM plexintel_viewer_owner,plexintel_ownership_owner;
\ir ../../api/db/migrations/optional/ownership/002_enrollment.sql
RESET ROLE;
\ir ../../api/db/migrations/optional/ownership/003_reporting.sql
RESET ROLE;
SET LOCAL search_path=pg_catalog,public,pg_temp;

COMMIT;
