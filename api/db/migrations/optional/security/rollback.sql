-- Only for the two dedicated logins with no pre-existing ordinary grants.
-- Retain all application tables, data, previous additive migrations and audit.
DELETE FROM public.plexintel_schema_version WHERE revision=1;
DROP FUNCTION public.lock_feedback_for_publication(),public.lock_scoring_settings(),public.lock_grouped_history();
DO $revoke$
DECLARE obj record;
BEGIN
 FOR obj IN
   SELECT relkind, relname FROM pg_catalog.pg_class
    WHERE relnamespace='public'::regnamespace AND relowner=current_user::regrole
    AND relkind IN ('r','p','S','v','m','f')
 LOOP
   EXECUTE format('REVOKE ALL ON %s public.%I FROM plexintel_runtime,plexintel_jobs',
      CASE WHEN obj.relkind='S' THEN 'SEQUENCE' ELSE 'TABLE' END,obj.relname);
 END LOOP;
END $revoke$;
