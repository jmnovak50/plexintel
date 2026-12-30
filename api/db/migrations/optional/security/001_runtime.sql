-- Executed in the ordinary owner transaction after the additive migrations.
SET LOCAL search_path = public,pg_catalog,pg_temp;
CREATE TABLE IF NOT EXISTS public.plexintel_schema_version (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    revision integer NOT NULL
);
REVOKE ALL ON public.plexintel_schema_version FROM PUBLIC;
GRANT SELECT ON public.plexintel_schema_version TO plexintel_runtime,plexintel_jobs;
GRANT SELECT ON users TO plexintel_runtime;
GRANT SELECT(user_id,username,plex_email,friendly_name,created_at,modified_at,display_timezone)
  ON users TO plexintel_jobs;
GRANT SELECT ON library,library_catalog_v,media_enriched_v,users_v,app_settings,
  actors,directors,genres,media_actors,media_directors,media_genres,
  watch_history,watch_history_playback_v,watch_history_enriched_v,user_feedback,feedback_reason,
  user_email_preferences,email_digest_runs,email_digest_deliveries,email_digest_content,
  pipeline_runs,pipeline_run_stages,
  expanded_recs_v,expanded_recs_w_label_v,
  show_rollups_v,season_rollups_v,recommendations,training_data,
  user_embeddings,media_embeddings,watch_embeddings,shap_prediction_context,
  shap_dimension_stats_current,shap_impact,embedding_feature_config,
  embedding_labels,embedding_label_governance_v,embedding_label_batches,
  embedding_label_requests,embedding_dimension_reviews,embedding_dimension_admin,
  embedding_dimension_actions,embedding_dimension_assessments,embedding_label_history,
  metadata_ingestion_events,pending_embedding_inference TO plexintel_runtime,plexintel_jobs;
GRANT INSERT(username,plex_email,friendly_name,plex_token,created_at,last_login,modified_at),
  UPDATE(plex_email,friendly_name,plex_token,last_login,modified_at,display_timezone)
  ON users TO plexintel_runtime;
GRANT INSERT(username,plex_email,friendly_name,created_at,modified_at),
  UPDATE(plex_email,friendly_name,modified_at) ON users TO plexintel_jobs;
GRANT INSERT,UPDATE ON pipeline_runs,pipeline_run_stages,
  email_digest_runs,email_digest_deliveries,email_digest_content,user_email_preferences
  TO plexintel_runtime,plexintel_jobs;
GRANT INSERT,UPDATE ON app_settings,feedback_reason,embedding_dimension_admin,embedding_dimension_reviews,
  embedding_label_batches,embedding_label_requests TO plexintel_runtime;
GRANT INSERT ON embedding_dimension_actions,embedding_dimension_assessments TO plexintel_runtime;
GRANT UPDATE ON embedding_labels TO plexintel_runtime;
GRANT INSERT,UPDATE,DELETE ON user_feedback TO plexintel_runtime;
GRANT DELETE ON pipeline_runs TO plexintel_jobs;
GRANT INSERT,UPDATE,DELETE ON library,media_actors,media_directors,media_genres,
  watch_history,pending_embedding_inference,media_embeddings,user_embeddings,watch_embeddings,
  training_data,recommendations,shap_impact,shap_prediction_context,shap_dimension_stats_current
  TO plexintel_jobs;
GRANT INSERT,UPDATE ON actors,directors,genres,embedding_feature_config,embedding_labels,
  embedding_label_batches,embedding_label_requests
  TO plexintel_jobs;
GRANT INSERT ON metadata_ingestion_events,embedding_label_history TO plexintel_jobs;
GRANT USAGE ON SEQUENCE user_feedback_id_seq TO plexintel_runtime;
GRANT USAGE ON SEQUENCE users_user_id_seq TO plexintel_runtime,plexintel_jobs;
GRANT SELECT ON SEQUENCE recommendations_id_seq,training_data_id_seq TO plexintel_jobs;
GRANT USAGE ON SEQUENCE actors_id_seq,directors_id_seq,genres_id_seq,library_rating_key_seq,
  recommendations_id_seq,training_data_id_seq,watch_history_watch_id_seq TO plexintel_jobs;

GRANT INSERT ON embedding_dimension_actions,embedding_dimension_assessments TO plexintel_jobs;
GRANT INSERT,UPDATE ON embedding_dimension_admin,embedding_dimension_reviews TO plexintel_jobs;
DO $optional$
BEGIN
 IF to_regclass('public.viewing_connection_state') IS NOT NULL THEN
   GRANT SELECT,INSERT,UPDATE ON viewing_connection_state TO plexintel_runtime,plexintel_jobs;
   GRANT SELECT,INSERT,UPDATE,DELETE ON viewing_connection_context TO plexintel_runtime,plexintel_jobs;
 END IF;
 IF to_regclass('public.show_recs_rollup_v') IS NOT NULL THEN
   GRANT SELECT ON show_recs_rollup_v,season_recs_rollup_v TO plexintel_runtime,plexintel_jobs;
 END IF;
 IF to_regclass('public.seerr_discovered_titles') IS NOT NULL THEN
   GRANT SELECT ON seerr_discovered_titles,seerr_discovery_runs,seerr_discovery_observations TO plexintel_runtime,plexintel_jobs;
   GRANT INSERT,UPDATE ON seerr_discovered_titles,seerr_discovery_runs TO plexintel_jobs;
   GRANT INSERT,UPDATE ON seerr_discovery_observations TO plexintel_jobs;
 END IF;
END $optional$;
INSERT INTO public.plexintel_schema_version(revision) VALUES (1)
ON CONFLICT (singleton) DO UPDATE SET revision=excluded.revision;
