-- Recheck current playhead progress so a title completed between scoring runs
-- leaves the published list as soon as grouped watch history records it.
CREATE OR REPLACE VIEW public.expanded_recs_w_label_v AS
 SELECT r.rating_key,
    r.username,
    uv.friendly_name,
    r.scored_at,
    m.media_type,
    m.show_title,
    m.title,
    m.season_number,
    m.episode_number,
    m.parent_rating_key,
    m.show_rating_key,
    m.rating,
    m.year,
    m.summary,
    m.duration,
    m.added_at,
    CASE
        WHEN (m.media_type = ANY (ARRAY['movie'::text, 'show'::text, 'series'::text])) THEN m.thumb_path
        WHEN (m.media_type = 'season'::text) THEN COALESCE(m.thumb_path, m.parent_thumb_path)
        WHEN (m.media_type = 'episode'::text) THEN COALESCE(m.parent_thumb_path, m.grandparent_thumb_path, m.thumb_path)
        ELSE COALESCE(m.thumb_path, m.parent_thumb_path, m.grandparent_thumb_path)
    END AS poster_path,
    g.genres,
    a.actors,
    d.directors,
    r.predicted_probability,
    (SELECT string_agg(display_label, ', ' ORDER BY max_shap DESC)
       FROM public.selected_embedding_labels(r.username, r.rating_key)) AS semantic_themes
   FROM public.recommendations r
     JOIN public.library m ON (r.rating_key = m.rating_key)
     JOIN public.users_v uv ON (r.username = uv.username)
     LEFT JOIN ( SELECT mg.media_id,
            string_agg(DISTINCT g.name, ', '::text) AS genres
           FROM public.media_genres mg
             JOIN public.genres g ON (mg.genre_id = g.id)
          GROUP BY mg.media_id) g ON (g.media_id = m.rating_key)
     LEFT JOIN ( SELECT ma.media_id,
            string_agg(a.name, ', '::text ORDER BY ma.cast_order NULLS LAST, a.name) AS actors
           FROM public.media_actors ma
             JOIN public.actors a ON (ma.actor_id = a.id)
          GROUP BY ma.media_id) a ON (a.media_id = m.rating_key)
     LEFT JOIN ( SELECT md.media_id,
            string_agg(DISTINCT d.name, ', '::text) AS directors
           FROM public.media_directors md
             JOIN public.directors d ON (md.director_id = d.id)
          GROUP BY md.media_id) d ON (d.media_id = m.rating_key)
  WHERE NOT EXISTS (
           SELECT 1
           FROM public.watch_history w
           WHERE w.username = r.username
             AND w.rating_key = r.rating_key
             AND w.percent_complete BETWEEN 0 AND 100
             AND (CASE
                    WHEN w.percent_complete >= 1 THEN w.percent_complete / 100.0
                    ELSE w.percent_complete
                  END) >= COALESCE(
                    (SELECT raw_value::double precision FROM public.app_settings
                     WHERE key = 'scoring.watched_engagement_threshold'),
                    0.50::double precision
                  )
        );
