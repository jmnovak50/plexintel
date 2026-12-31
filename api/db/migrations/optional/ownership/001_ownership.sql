-- Explicit operator transaction only. No startup DDL, backfill or runtime grants.
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path = pg_catalog, pg_temp;
DO $$
BEGIN
    IF current_user <> 'plexintel_ownership_owner' OR EXISTS (
        SELECT FROM pg_roles r WHERE r.rolname = current_user AND
            (r.rolcanlogin OR r.rolsuper OR r.rolbypassrls OR r.rolcreatedb OR
             r.rolcreaterole OR r.rolreplication OR EXISTS (
                 SELECT FROM pg_auth_members WHERE member = r.oid OR roleid = r.oid
             ))
    ) THEN
        RAISE EXCEPTION 'Expected isolated NOLOGIN ownership owner';
    END IF;
    IF to_regnamespace('plexintel_ownership_retired') IS NOT NULL THEN
        RAISE EXCEPTION 'Retired ownership data requires explicit recovery';
    END IF;
    IF EXISTS (
        SELECT FROM pg_default_acl d, LATERAL aclexplode(d.defaclacl) acl
        WHERE d.defaclrole = current_user::regrole AND d.defaclnamespace = 0
          AND acl.grantee NOT IN (0, d.defaclrole)
    ) THEN
        RAISE EXCEPTION 'Unexpected default grants on ownership objects';
    END IF;
END $$;
-- Refuse to adopt an existing schema or partially installed objects.
CREATE SCHEMA plexintel_ownership;
REVOKE ALL ON SCHEMA plexintel_ownership FROM PUBLIC;

CREATE TABLE plexintel_ownership.personal_ownership (
    binding_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    issuer text COLLATE "C" NOT NULL CHECK (
        length(issuer) <= 512 AND issuer ~ '^https://[^[:space:]?#@]+$'),
    subject text COLLATE "C" NOT NULL CHECK (subject ~ '^[!-~]{1,255}$'),
    local_id integer REFERENCES public.users(user_id) ON DELETE SET NULL,
    plex_account_id bigint NOT NULL CHECK (plex_account_id > 0),
    verification_method text NOT NULL CHECK (verification_method = 'plex_pin'),
    provenance text NOT NULL CHECK (provenance = 'plex.tv/users/account'),
    verified_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended','revoked')),
    revoked_at timestamptz,
    revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    CHECK (local_id IS NOT NULL OR status = 'revoked'),
    CHECK ((status = 'revoked') = (revoked_at IS NOT NULL))
);

-- Suspension reserves all three identities until explicit revocation.
CREATE UNIQUE INDEX one_principal ON plexintel_ownership.personal_ownership (issuer,subject)
    WHERE status <> 'revoked';
CREATE UNIQUE INDEX one_local ON plexintel_ownership.personal_ownership (local_id)
    WHERE status <> 'revoked';
CREATE UNIQUE INDEX one_plex ON plexintel_ownership.personal_ownership (plex_account_id)
    WHERE status <> 'revoked';

-- Identity and proof remain on the immutable parent. No general payload,
-- request metadata, tokens or mutable profile fields in the event stream.
CREATE TABLE plexintel_ownership.ownership_change (
    binding_id bigint NOT NULL REFERENCES plexintel_ownership.personal_ownership,
    revision bigint NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    changed_by name NOT NULL DEFAULT session_user,
    local_id integer NOT NULL,
    previous_status text,
    status text NOT NULL,
    event text NOT NULL CHECK (event IN ('verified','suspended','revoked','local_removed')),
    PRIMARY KEY (binding_id,revision)
);

CREATE FUNCTION plexintel_ownership.guard_binding()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_TABLE_SCHEMA <> 'plexintel_ownership' THEN
        RAISE EXCEPTION 'Ownership schema retired';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.local_id IS NULL OR NEW.status <> 'active' OR NEW.revision <> 1
           OR NEW.revoked_at IS NOT NULL THEN
            RAISE EXCEPTION 'Invalid initial ownership state';
        END IF;
        NEW.verified_at := clock_timestamp();
        RETURN NEW;
    END IF;

    IF (NEW.binding_id, NEW.issuer, NEW.subject, NEW.plex_account_id, NEW.verification_method,
        NEW.provenance, NEW.verified_at, NEW.revoked_at) IS DISTINCT FROM
       (OLD.binding_id, OLD.issuer, OLD.subject, OLD.plex_account_id, OLD.verification_method,
        OLD.provenance, OLD.verified_at, OLD.revoked_at) THEN
        RAISE EXCEPTION 'Ownership identity and proof are immutable';
    END IF;
    IF OLD.local_id IS NOT NULL AND NEW.local_id IS NULL AND pg_trigger_depth() > 1 THEN
        -- FK deletion also detaches previously revoked rows. Preserve the
        -- original revocation instant and the old local ID in the audit.
        NEW.status := 'revoked';
        NEW.revision := OLD.revision + 1;
    ELSIF NEW.local_id IS DISTINCT FROM OLD.local_id OR NEW.revision <> OLD.revision + 1
          OR OLD.status = 'revoked' OR NEW.status = OLD.status OR NEW.status = 'active' THEN
        RAISE EXCEPTION 'Invalid ownership transition or stale revision';
    END IF;
    IF NEW.status = 'revoked' AND OLD.revoked_at IS NULL THEN
        NEW.revoked_at := clock_timestamp();
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION plexintel_ownership.record_change()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    INSERT INTO plexintel_ownership.ownership_change
        (binding_id, revision, local_id, previous_status, status, event)
    VALUES (NEW.binding_id, NEW.revision, coalesce(NEW.local_id, OLD.local_id), OLD.status,
            NEW.status, CASE WHEN TG_OP = 'INSERT' THEN 'verified'
                             WHEN NEW.local_id IS NULL THEN 'local_removed'
                             ELSE NEW.status END);
    RETURN NULL;
END $$;

CREATE FUNCTION plexintel_ownership.protect_history()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    -- Only the binding trigger appends events. Table ACLs remain the
    -- privilege boundary, including against unrelated triggers.
    IF TG_OP = 'INSERT' AND pg_trigger_depth() > 1 THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Ownership history is append-only';
END $$;
CREATE TRIGGER guard_binding BEFORE INSERT OR UPDATE ON plexintel_ownership.personal_ownership
    FOR EACH ROW EXECUTE FUNCTION plexintel_ownership.guard_binding();
CREATE TRIGGER record_change AFTER INSERT OR UPDATE ON plexintel_ownership.personal_ownership
    FOR EACH ROW EXECUTE FUNCTION plexintel_ownership.record_change();
CREATE TRIGGER preserve_bindings BEFORE DELETE OR TRUNCATE ON plexintel_ownership.personal_ownership
    FOR EACH STATEMENT EXECUTE FUNCTION plexintel_ownership.protect_history();
CREATE TRIGGER preserve_changes BEFORE DELETE OR UPDATE OR TRUNCATE ON plexintel_ownership.ownership_change
    FOR EACH STATEMENT EXECUTE FUNCTION plexintel_ownership.protect_history();
CREATE TRIGGER internal_events BEFORE INSERT ON plexintel_ownership.ownership_change
    FOR EACH ROW EXECUTE FUNCTION plexintel_ownership.protect_history();

REVOKE ALL ON ALL TABLES IN SCHEMA plexintel_ownership FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA plexintel_ownership FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA plexintel_ownership FROM PUBLIC;
