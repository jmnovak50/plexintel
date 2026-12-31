-- Disable reporting, drain requests and run in one transaction before rolling back 002.
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path = pg_catalog, pg_temp;
SET LOCAL ROLE plexintel_ownership_owner;
DROP FUNCTION plexintel_ownership.resolve_self(text,text,text,uuid,text);
REVOKE USAGE ON SCHEMA plexintel_ownership FROM plexintel_self_reader;
RESET ROLE;
REVOKE SELECT (rating_key,media_type,title,year,show_title,season_number,episode_number,duration)
    ON public.library FROM plexintel_self_reader;
REVOKE USAGE ON SCHEMA public FROM plexintel_self_reader;
