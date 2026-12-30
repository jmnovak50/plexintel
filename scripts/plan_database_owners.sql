-- Read only. Review both columns and every object before applying any ALTER.
-- psql -X -At -v from_role=... -v to_role=... -f scripts/plan_database_owners.sql
WITH ordinary AS (
 SELECT CASE c.relkind WHEN 'r' THEN 'TABLE' WHEN 'p' THEN 'TABLE'
        WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW'
        WHEN 'S' THEN 'SEQUENCE' END AS kind,
        format('public.%I',c.relname) AS identity,
        CASE c.relkind WHEN 'S' THEN 2 WHEN 'v' THEN 3 ELSE 1 END AS priority
 FROM pg_catalog.pg_class c
 WHERE c.relnamespace='public'::regnamespace AND c.relowner=:'from_role'::regrole
   AND c.relkind IN ('r','p','S','v','m')
   AND NOT EXISTS (SELECT FROM pg_catalog.pg_depend d
        WHERE d.classid='pg_class'::regclass AND d.objid=c.oid
          AND (d.deptype='e' OR (c.relkind='S' AND d.deptype IN ('a','i'))))
 UNION ALL
 SELECT 'FUNCTION',format('public.%I(%s)',p.proname,pg_get_function_identity_arguments(p.oid)),4
 FROM pg_catalog.pg_proc p
 WHERE p.pronamespace='public'::regnamespace AND p.proowner=:'from_role'::regrole
   AND p.prokind='f' AND NOT p.prosecdef
   AND NOT EXISTS (SELECT FROM pg_catalog.pg_depend d
        WHERE d.classid='pg_proc'::regclass AND d.objid=p.oid AND d.deptype='e')
)
SELECT format('ALTER %s %s OWNER TO %I;',kind,identity,:'to_role') AS proposed,
       format('ALTER %s %s OWNER TO %I;',kind,identity,:'from_role') AS reverse
FROM ordinary ORDER BY priority,identity;
