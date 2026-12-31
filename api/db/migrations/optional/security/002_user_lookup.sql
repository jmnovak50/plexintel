-- Revision 1 permission repair. The bootstrap schema supplies users_v but
-- lacks the historical users_full_v. Never replace an existing installation's
-- view, which may also contain plex_email and plex_token.
DO $lookup$
BEGIN
    IF to_regclass('public.users_full_v') IS NULL THEN
        CREATE VIEW public.users_full_v AS
        SELECT u.user_id, u.username, uv.friendly_name,
               u.last_login, u.created_at, u.modified_at
          FROM public.users u JOIN public.users_v uv ON uv.username = u.username;
    END IF;
END $lookup$;

GRANT SELECT (user_id, username, friendly_name, created_at, last_login, modified_at)
    ON public.users_full_v TO plexintel_runtime;
