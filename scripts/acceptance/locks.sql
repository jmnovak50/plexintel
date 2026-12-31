-- Assertions on the installed production routines, never substitute SQL.
DO $check$
BEGIN
 IF current_database() <> 'fixture' OR current_user <> 'testowner'
    OR current_setting('listen_addresses') <> '' OR current_setting('port') <> '5432'
    OR (SELECT count(*) FROM pg_proc p
        WHERE p.pronamespace='public'::regnamespace AND p.pronargs=0
        AND p.proname IN ('lock_feedback_for_publication','lock_scoring_settings','lock_grouped_history')
        AND p.prosecdef AND p.proowner='plexintel_schema_owner'::regrole
        AND p.proconfig=ARRAY['search_path=pg_catalog, pg_temp']
        AND has_function_privilege('plexintel_jobs',p.oid,'EXECUTE')
        AND NOT EXISTS (SELECT FROM aclexplode(p.proacl) a
                        WHERE a.grantee NOT IN (p.proowner,'plexintel_jobs'::regrole))) <> 3 THEN
   RAISE EXCEPTION 'Unexpected fixture or lock privileges';
 END IF;
END $check$;
