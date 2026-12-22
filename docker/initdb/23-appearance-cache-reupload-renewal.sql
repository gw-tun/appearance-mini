-- Reusing a live reference on upload refreshes its deadline without changing its payload.
CREATE OR REPLACE FUNCTION appearance_query_cache_reuse(
    p_hash BYTEA, p_model TEXT, p_encoder TEXT, p_ttl INTERVAL
) RETURNS UUID LANGUAGE plpgsql AS $$
DECLARE
    existing UUID;
    cutoff TIMESTAMPTZ;
BEGIN
    -- Use the same lock order as search renewal: cache first, then the reference.
    PERFORM 1 FROM appearance_query_cache WHERE singleton FOR SHARE;
    SELECT id INTO existing FROM appearance_queries
    WHERE image_hash = p_hash AND model_id = p_model AND encoder_identity = p_encoder
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    cutoff := clock_timestamp();
    UPDATE appearance_queries SET expires_at = cutoff + p_ttl
    WHERE id = existing AND expires_at > cutoff RETURNING id INTO existing;
    RETURN existing;
END;
$$;

CREATE OR REPLACE FUNCTION appearance_query_cache_admit(
    p_id UUID, p_image BYTEA, p_vector REAL[], p_model TEXT, p_encoder TEXT,
    p_hash BYTEA, p_ttl INTERVAL, p_limit BIGINT
) RETURNS UUID LANGUAGE plpgsql AS $$
DECLARE
    used BIGINT;
    payload BIGINT := octet_length(p_image)::BIGINT + 4::BIGINT * cardinality(p_vector);
    existing UUID;
    removed BIGINT;
BEGIN
    IF payload > p_limit THEN
        RAISE EXCEPTION 'Image reference exceeds the cache limit';
    END IF;
    used := appearance_query_cache_lock(p_ttl);

    -- A parallel request may have stored the same image during inference.
    existing := appearance_query_cache_reuse(p_hash, p_model, p_encoder, p_ttl);
    IF existing IS NOT NULL THEN
        RETURN existing;
    END IF;

    -- With the cache locked, any remaining match is expired.
    DELETE FROM appearance_queries
    WHERE image_hash = p_hash AND model_id = p_model AND encoder_identity = p_encoder
    RETURNING cache_bytes INTO removed;
    used := used - COALESCE(removed, 0);
    used := used - appearance_query_cache_trim(used - (p_limit - payload));
    INSERT INTO appearance_queries (id, image, embedding, model_id, encoder_identity, image_hash, expires_at)
    VALUES (p_id, p_image, p_vector, p_model, p_encoder, p_hash, clock_timestamp() + p_ttl);
    UPDATE appearance_query_cache SET used_bytes = used + payload WHERE singleton;
    RETURN p_id;
END;
$$;
