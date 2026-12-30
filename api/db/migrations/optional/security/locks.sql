CREATE OR REPLACE FUNCTION public.lock_feedback_for_publication() RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS
'LOCK TABLE public.user_feedback IN SHARE MODE';
CREATE OR REPLACE FUNCTION public.lock_scoring_settings() RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS
'LOCK TABLE public.app_settings IN SHARE MODE NOWAIT';
CREATE OR REPLACE FUNCTION public.lock_grouped_history() RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS
'LOCK TABLE public.watch_history,public.watch_sessions,public.watch_session_memberships,public.watch_embeddings IN SHARE ROW EXCLUSIVE MODE NOWAIT';
REVOKE ALL ON FUNCTION public.lock_feedback_for_publication(),public.lock_scoring_settings(),public.lock_grouped_history() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.lock_feedback_for_publication(),public.lock_scoring_settings(),public.lock_grouped_history() TO plexintel_jobs;
GRANT SELECT (source_event_id,source_reference_id,rating_key,username) ON public.watch_sessions TO plexintel_jobs;
GRANT SELECT, INSERT, UPDATE(watch_id) ON public.watch_session_memberships TO plexintel_jobs;
