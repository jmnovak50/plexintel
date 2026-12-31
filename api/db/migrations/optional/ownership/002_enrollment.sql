-- Optional operator transaction after Phase B, viewer migrations and pgcrypto.
-- Provision the isolated login and the NOLOGIN owner separately.
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path = pg_catalog, pg_temp;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_namespace WHERE nspname='plexintel_ownership'
                  AND nspowner='plexintel_ownership_owner'::regrole)
       OR (SELECT count(*) FROM pg_roles r
           WHERE r.rolname IN ('plexintel_ownership_owner','plexintel_enrollment')
             AND r.rolcanlogin = (r.rolname='plexintel_enrollment')
             AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication
                      OR r.rolbypassrls OR EXISTS (
                        SELECT FROM pg_auth_members WHERE member=r.oid OR roleid=r.oid))) <> 2
       OR NOT EXISTS (SELECT FROM pg_extension WHERE extname='pgcrypto'
                      AND extnamespace='public'::regnamespace)
       OR has_schema_privilege('plexintel_enrollment','public','CREATE')
       OR has_database_privilege('plexintel_enrollment',current_database(),'CREATE')
       OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                  WHERE n.nspname IN ('public','plexintel_analytics','plexintel_ownership')
                    AND c.relkind IN ('r','p','v','m','f')
                    AND (has_table_privilege('plexintel_enrollment',c.oid,'DELETE,TRUNCATE,TRIGGER')
                      OR has_any_column_privilege('plexintel_enrollment',c.oid,'INSERT,UPDATE,REFERENCES')))
       OR EXISTS (SELECT FROM pg_default_acl d, LATERAL aclexplode(d.defaclacl) a
                  WHERE d.defaclrole='plexintel_ownership_owner'::regrole
                    AND a.grantee NOT IN (0,d.defaclrole)) THEN
        RAISE EXCEPTION 'Unexpected enrollment privileges or dependencies';
    END IF;
END $$;
GRANT USAGE ON SCHEMA public, plexintel_analytics TO plexintel_ownership_owner;
GRANT SELECT (user_id,username,friendly_name) ON public.users TO plexintel_ownership_owner;
GRANT SELECT ON plexintel_analytics.viewer_link, plexintel_analytics.viewer_change,
    plexintel_analytics.viewer_refresh TO plexintel_ownership_owner;
SET LOCAL ROLE plexintel_ownership_owner;
-- Empty until separately provisioned. Application DB credentials alone cannot
-- mint evidence. This key is independent of the OAuth and Plex credentials.
CREATE TABLE plexintel_ownership.enrollment_config (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    verification_key bytea NOT NULL CHECK (octet_length(verification_key)=32),
    issuer text NOT NULL, client_id text NOT NULL,
    server_id uuid NOT NULL, machine_id text NOT NULL
);
REVOKE ALL ON plexintel_ownership.enrollment_config FROM PUBLIC;

CREATE FUNCTION plexintel_ownership.submit_enrollment(payload text, signature bytea)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    cfg plexintel_ownership.enrollment_config%ROWTYPE;
    msg jsonb;
    op text;
    expires bigint;
    plex bigint;
    ext text;
    link plexintel_analytics.viewer_link%ROWTYPE;
    proof record;
    snapshot text;
    result text;
BEGIN
    SELECT * INTO STRICT cfg FROM plexintel_ownership.enrollment_config;
    IF payload IS NULL OR octet_length(payload)>4096 OR signature IS NULL
       OR sha256(public.hmac(convert_to(payload,'UTF8'),cfg.verification_key,'sha256')) <> sha256(signature)
    THEN RETURN 'denied'; END IF;
    msg := payload::jsonb;
    op := msg->>'op';
    expires := (msg->>'expires')::bigint;
    IF (msg->>'tx'=pg_current_xact_id()::text AND msg->>'iss'=cfg.issuer
        AND msg->>'client'=cfg.client_id AND msg->>'sub' ~ '^[!-~]{1,255}$'
        AND op IN ('status','preview','confirm')
        AND expires > extract(epoch FROM clock_timestamp())
        AND expires <= extract(epoch FROM clock_timestamp())+300) IS NOT TRUE
    THEN RETURN 'denied'; END IF;
    IF op='status' THEN
        SELECT CASE WHEN bool_or(status='active') THEN 'linked'
                    WHEN count(*)>0 THEN 'denied' ELSE 'available' END INTO result
          FROM plexintel_ownership.personal_ownership
         WHERE issuer=cfg.issuer AND subject=msg->>'sub';
        RETURN result;
    END IF;
    plex := (msg->>'plex')::bigint;
    ext := msg->>'external';
    IF (plex>1 AND (msg->>'server')::uuid=cfg.server_id AND msg->>'machine'=cfg.machine_id
        AND ext IN ('1',plex::text) AND (msg->>'global_id' IS NULL OR msg->>'global_id'=plex::text)
        AND (ext<>'1' OR msg->>'global_id'=plex::text)) IS NOT TRUE
    THEN RETURN 'denied'; END IF;

    -- Use the existing reconciliation lock. Never wait for a refresh and
    -- then authorize against a snapshot taken before it.
    IF NOT pg_try_advisory_xact_lock(hashtext('plexintel.viewer_sync'),hashtext(cfg.server_id::text))
    THEN RETURN 'denied'; END IF;
    SELECT * INTO STRICT link FROM plexintel_analytics.viewer_link
        WHERE server_id=cfg.server_id AND (account_id=(msg->>'account')::uuid
            OR identity_id=(msg->>'identity')::uuid OR external_id IN (ext,plex::text)
            OR global_id=plex::text);
    IF (link.status='verified' AND link.machine_id=cfg.machine_id AND link.local_id IS NOT NULL
        AND link.identity_id=(msg->>'identity')::uuid AND link.account_id=(msg->>'account')::uuid
        AND link.external_id=ext AND link.global_id IS NOT DISTINCT FROM (msg->>'global_id')
        AND link.verified_at BETWEEN clock_timestamp()-interval '36 hours' AND clock_timestamp()
        AND (SELECT count(*) FROM plexintel_analytics.viewer_link
             WHERE server_id=cfg.server_id AND local_id=link.local_id)=1
        AND EXISTS (SELECT FROM plexintel_analytics.viewer_refresh WHERE server_id=cfg.server_id
                    AND state='success' AND succeeded_at BETWEEN link.verified_at AND clock_timestamp())
        AND EXISTS (SELECT FROM public.users u WHERE u.user_id=link.local_id AND u.username<>''
                    AND encode(sha256(convert_to(u.username,'UTF8')),'hex')=msg->>'name_digest'
                    AND link.provenance='plex_directory:'||encode(sha256(convert_to(u.username,'UTF8')
                        ||decode('00','hex')||convert_to(coalesce(u.friendly_name,''),'UTF8')),'hex')))
       IS NOT TRUE THEN RETURN 'denied'; END IF;
    SELECT change_id, after_state INTO STRICT proof FROM plexintel_analytics.viewer_change
        WHERE server_id=cfg.server_id AND account_id=link.account_id
        ORDER BY change_id DESC LIMIT 1;
    IF proof.after_state IS DISTINCT FROM jsonb_build_object(
        'machine_id',link.machine_id,'external_id',ext,'global_id',link.global_id,
        'identity_id',link.identity_id,'local_id',link.local_id,'status','verified',
        'provenance',link.provenance)
    THEN RETURN 'denied'; END IF;
    -- Self-service never recovers a historical identity, even after an FK
    -- deletion detached the local ID. Recovery needs independent review.
    IF EXISTS (SELECT FROM plexintel_ownership.personal_ownership
               WHERE (issuer=cfg.issuer AND subject=msg->>'sub') OR plex_account_id=plex
                     OR local_id=link.local_id)
       OR EXISTS (SELECT FROM plexintel_ownership.ownership_change WHERE local_id=link.local_id)
    THEN RETURN 'denied'; END IF;
    snapshot := encode(sha256(convert_to(jsonb_build_array(cfg.issuer,msg->>'sub',proof.change_id,proof.after_state,
                       link.account_id,cfg.server_id)::text,'UTF8')),'hex');
    IF op='preview' THEN RETURN snapshot; END IF;
    IF snapshot IS DISTINCT FROM (msg->>'snapshot') OR expires<=extract(epoch FROM clock_timestamp())
    THEN RETURN 'denied'; END IF;
    INSERT INTO plexintel_ownership.personal_ownership
        (issuer,subject,local_id,plex_account_id,verification_method,provenance)
        VALUES (cfg.issuer,msg->>'sub',link.local_id,plex,'plex_pin','plex.tv/users/account');
    IF expires<=extract(epoch FROM clock_timestamp()) THEN RAISE EXCEPTION 'Expired'; END IF;
    RETURN 'created';
EXCEPTION WHEN no_data_found OR too_many_rows OR unique_violation OR foreign_key_violation THEN
    RETURN 'denied';
END $$;
REVOKE ALL ON FUNCTION plexintel_ownership.submit_enrollment(text,bytea) FROM PUBLIC;
GRANT USAGE ON SCHEMA plexintel_ownership TO plexintel_enrollment;
GRANT EXECUTE ON FUNCTION plexintel_ownership.submit_enrollment(text,bytea) TO plexintel_enrollment;
RESET ROLE;
