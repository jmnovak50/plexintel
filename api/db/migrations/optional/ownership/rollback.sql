-- Retire atomically under the same restricted owner. Keep all evidence.
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path = pg_catalog, pg_temp;
DO $$
BEGIN
    IF current_user <> 'plexintel_ownership_owner' OR NOT EXISTS (
        SELECT FROM pg_namespace WHERE nspname = 'plexintel_ownership'
            AND nspowner = current_user::regrole
    ) THEN
        RAISE EXCEPTION 'Unexpected ownership schema owner';
    END IF;
END $$;
LOCK TABLE plexintel_ownership.personal_ownership IN ACCESS EXCLUSIVE MODE;
UPDATE plexintel_ownership.personal_ownership SET status = 'revoked', revision = revision + 1
    WHERE status <> 'revoked';
-- No retired trigger or reference may interfere with subsequent account deletion.
ALTER TABLE plexintel_ownership.personal_ownership DROP CONSTRAINT personal_ownership_local_id_fkey;
ALTER SCHEMA plexintel_ownership RENAME TO plexintel_ownership_retired;
