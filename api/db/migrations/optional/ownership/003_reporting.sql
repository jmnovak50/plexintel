-- Operator transaction only, after 002. Provision a fresh isolated LOGIN separately.
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path = pg_catalog, pg_temp;
DO $$
BEGIN
    IF (SELECT count(*) FROM pg_roles r
        WHERE r.rolname IN ('plexintel_ownership_owner','plexintel_self_reader')
          AND r.rolcanlogin = (r.rolname='plexintel_self_reader')
          AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication
              OR r.rolbypassrls OR EXISTS (
                  SELECT FROM pg_auth_members WHERE member=r.oid OR roleid=r.oid))) <> 2
       OR (SELECT nspowner FROM pg_namespace WHERE nspname='plexintel_ownership')
          IS DISTINCT FROM 'plexintel_ownership_owner'::regrole
       OR has_database_privilege('plexintel_self_reader',current_database(),'CREATE')
       OR has_function_privilege('plexintel_self_reader',
                  'plexintel_ownership.submit_enrollment(text,bytea)','EXECUTE')
       OR EXISTS (SELECT FROM pg_namespace n WHERE n.nspname IN
                  ('public','plexintel_analytics','plexintel_ownership')
                  AND has_schema_privilege('plexintel_self_reader',n.oid,'CREATE'))
       OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                  WHERE n.nspname IN ('public','plexintel_analytics','plexintel_ownership')
                    AND c.relkind IN ('r','p','v','m','f')
                    AND (has_table_privilege('plexintel_self_reader',c.oid,'DELETE,TRUNCATE,TRIGGER')
                      OR has_any_column_privilege('plexintel_self_reader',c.oid,'SELECT,INSERT,UPDATE,REFERENCES')))
       OR EXISTS (SELECT FROM pg_default_acl d, LATERAL aclexplode(d.defaclacl) a
                  WHERE d.defaclrole='plexintel_ownership_owner'::regrole
                    AND a.grantee NOT IN (0,d.defaclrole)) THEN
        RAISE EXCEPTION 'Unexpected reporting privileges';
    END IF;
END $$;
GRANT USAGE ON SCHEMA public TO plexintel_self_reader;
GRANT SELECT (rating_key,media_type,title,year,show_title,season_number,episode_number,duration)
    ON public.library TO plexintel_self_reader;
SET LOCAL ROLE plexintel_ownership_owner;
CREATE FUNCTION plexintel_ownership.resolve_self(
    iss text, sub text, client text, server uuid, machine text)
RETURNS TABLE (state text, binding bigint, revision bigint, local_id integer, plex bigint,
               external_id text, global_id text, account text, identity_key text,
               name_digest text, change_id bigint)
LANGUAGE plpgsql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    b plexintel_ownership.personal_ownership%ROWTYPE;
BEGIN
    state := 'denied';
    IF NOT EXISTS (SELECT FROM plexintel_ownership.enrollment_config c WHERE
        (c.issuer,c.client_id,c.server_id,c.machine_id)=(iss,client,server,machine))
    THEN RETURN NEXT; RETURN; END IF;
    -- A revoked predecessor cannot mask a separately verified replacement.
    BEGIN
        SELECT * INTO STRICT b FROM plexintel_ownership.personal_ownership p
          WHERE p.issuer=iss AND p.subject=sub AND p.status<>'revoked';
    EXCEPTION
        WHEN too_many_rows THEN RETURN NEXT; RETURN;
        WHEN no_data_found THEN
            state := CASE WHEN EXISTS (SELECT FROM plexintel_ownership.personal_ownership p
                         WHERE p.issuer=iss AND p.subject=sub) THEN 'revoked' ELSE 'missing' END;
            RETURN NEXT; RETURN;
    END;
    IF b.status <> 'active' THEN state := b.status; RETURN NEXT; RETURN; END IF;
    -- Partial unique indexes reserve each non-revoked principal, local ID and Plex ID.
    RETURN QUERY
    SELECT 'active'::text,b.binding_id,b.revision,b.local_id,b.plex_account_id,
           l.external_id,l.global_id,l.account_id::text,l.identity_id::text,
           encode(sha256(convert_to(u.username,'UTF8')),'hex'),proof.change_id
    FROM public.users u
    JOIN plexintel_analytics.viewer_link l ON l.local_id=u.user_id AND l.server_id=server
    JOIN plexintel_analytics.viewer_refresh r ON r.server_id=l.server_id
    JOIN LATERAL (SELECT v.change_id,v.after_state FROM plexintel_analytics.viewer_change v
                  WHERE v.server_id=l.server_id AND v.account_id=l.account_id
                  ORDER BY v.change_id DESC LIMIT 1) proof ON true
    WHERE u.user_id=b.local_id AND u.username<>'' AND b.plex_account_id>1
      AND EXISTS (SELECT FROM plexintel_ownership.ownership_change a WHERE a.binding_id=b.binding_id
                  AND a.revision=b.revision AND a.status='active' AND a.local_id=b.local_id)
      AND l.status='verified' AND l.machine_id=machine
      AND l.verified_at BETWEEN statement_timestamp()-interval '36 hours' AND statement_timestamp()
      AND r.state='success' AND r.succeeded_at BETWEEN l.verified_at AND statement_timestamp()
      AND l.provenance='plex_directory:'||encode(sha256(convert_to(u.username,'UTF8')
           ||decode('00','hex')||convert_to(coalesce(u.friendly_name,''),'UTF8')),'hex')
      AND proof.after_state=jsonb_build_object(
        'machine_id',l.machine_id,'external_id',l.external_id,'global_id',l.global_id,
        'identity_id',l.identity_id,'local_id',l.local_id,'status','verified','provenance',l.provenance)
      AND NOT EXISTS (SELECT FROM plexintel_analytics.viewer_link x
        WHERE x.server_id=server AND x.account_id<>l.account_id
          AND (x.local_id=b.local_id OR x.identity_id=l.identity_id
            OR x.external_id IN (l.external_id,b.plex_account_id::text) OR x.global_id=b.plex_account_id::text));
    IF NOT FOUND THEN RETURN NEXT; END IF;
END $$;
REVOKE ALL ON FUNCTION plexintel_ownership.resolve_self(text,text,text,uuid,text) FROM PUBLIC;
GRANT USAGE ON SCHEMA plexintel_ownership TO plexintel_self_reader;
GRANT EXECUTE ON FUNCTION plexintel_ownership.resolve_self(text,text,text,uuid,text) TO plexintel_self_reader;
RESET ROLE;
