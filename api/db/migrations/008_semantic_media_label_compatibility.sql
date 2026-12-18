-- Read historical provenance from the existing feature configuration registry.
-- Leave label rows, assessments and recommendation views in place.
CREATE OR REPLACE FUNCTION public.semantic_label_compatible(
    label_dimension integer, label_config_id text, label_feature_space_id text,
    label_contract_hash text, label_encoder_digest text, active_config_id text, active_metadata jsonb
) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT COALESCE(
        active_metadata->>'architecture'='public-text-predictor/1.0'
        AND active_metadata->>'ordering'='media_text,user'
        AND label_encoder_digest=active_metadata->>'encoder_digest'
        AND CASE WHEN label_config_id=active_config_id THEN
            label_feature_space_id=active_metadata->>'feature_space_id'
            AND label_contract_hash=active_metadata->>'contract_hash'
        ELSE
            label_dimension >= 0 AND label_dimension < 768
            AND active_metadata->>'embedding_model'='embeddinggemma-2'
            AND active_metadata->>'feature_space_id'=active_metadata->>'contract_hash'
            AND active_config_id=left(active_metadata->>'feature_space_id',24)
            AND active_metadata->'feature_groups'->0='{"name":"media_text","start":0,"width":768}'::jsonb
            AND active_metadata->'feature_names'->>label_dimension='media_text_'||label_dimension
            AND label_encoder_digest ~ '^[a-f0-9]{64}$'
            AND active_metadata->'contract'->'encoder'->>'digest'=label_encoder_digest
            AND active_metadata->'contract'->'encoder' @> '{"name":"embeddinggemma-2:latest","dimensions":768}'::jsonb
            AND NULLIF(active_metadata->'contract'->'encoder'->>'normalization','') IS NOT NULL
            AND active_metadata->'contract'->'encoder'->>'num_ctx' ~ '^[1-9][0-9]*$'
            AND active_metadata->'contract'->'encoder'->>'num_batch' ~ '^[1-9][0-9]*$'
            AND jsonb_typeof(active_metadata->'contract'->'media_serializer')='string'
            AND NULLIF(active_metadata->'contract'->>'media_serializer','') IS NOT NULL
            AND EXISTS (
                SELECT 1 FROM public.embedding_feature_config origin
                WHERE origin.config_id=label_config_id
                  AND origin.config_id=left(label_feature_space_id,24)
                  AND label_feature_space_id ~ '^[a-f0-9]{64}$'
                  AND label_contract_hash=label_feature_space_id
                  AND origin.metadata->>'feature_space_id'=label_feature_space_id
                  AND origin.metadata->>'contract_hash'=label_contract_hash
                  AND origin.metadata->>'encoder_digest'=label_encoder_digest
                  AND origin.metadata->>'architecture'=active_metadata->>'architecture'
                  AND origin.metadata->>'ordering'=active_metadata->>'ordering'
                  AND origin.metadata->>'embedding_model'=active_metadata->>'embedding_model'
                  AND origin.metadata->'feature_groups'->0=active_metadata->'feature_groups'->0
                  AND origin.metadata->'feature_names'->>label_dimension='media_text_'||label_dimension
                  AND origin.metadata->'contract'->'encoder'=active_metadata->'contract'->'encoder'
                  AND origin.metadata->'contract'->'media_serializer'=active_metadata->'contract'->'media_serializer'
            )
        END, false)
$$;

CREATE OR REPLACE FUNCTION public.selected_embedding_labels(
    prediction_user text, prediction_title integer,
    dimension_start integer DEFAULT 0, dimension_end integer DEFAULT 2147483647,
    label_limit integer DEFAULT 3
) RETURNS TABLE(display_label text, max_shap double precision, dimensions integer[])
LANGUAGE sql STABLE AS $$
    SELECT el.display_label, MAX(si.shap_value), ARRAY_AGG(DISTINCT si.dimension)
    FROM public.shap_impact si
    JOIN public.embedding_labels el ON el.dimension=si.dimension
    JOIN public.embedding_feature_config c ON c.active
    WHERE si.user_id=prediction_user AND si.rating_key=prediction_title
      AND si.dimension>=dimension_start AND si.dimension<dimension_end
      AND si.shap_value>0 AND el.explainable IS TRUE
      AND COALESCE(el.needs_review,false) IS NOT TRUE
      AND NULLIF(BTRIM(el.display_label),'') IS NOT NULL
      AND public.semantic_label_compatible(el.dimension,el.config_id,el.feature_space_id,
          el.contract_hash,el.encoder_digest,c.config_id,c.metadata)
      AND EXISTS (
          SELECT 1 FROM public.shap_prediction_context context
          JOIN public.recommendations r ON r.username=context.username
              AND r.rating_key=context.rating_key AND r.scored_at=context.scored_at
          WHERE context.username=prediction_user AND context.rating_key=prediction_title
            AND context.config_id=c.config_id AND context.model_version=c.metadata->>'model_sha256'
      )
      AND NOT EXISTS (
          SELECT 1 FROM public.embedding_dimension_admin a
          WHERE a.config_id IN (c.config_id,el.config_id) AND a.dimension=si.dimension AND a.suppressed
      )
    GROUP BY el.display_label ORDER BY MAX(si.shap_value) DESC LIMIT label_limit
$$;
