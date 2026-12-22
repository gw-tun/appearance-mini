-- Support sub-hour cache lifetimes without changing existing deadlines.
-- The interval overloads let the application specify seconds explicitly.

-- First activation assigns deadlines to legacy rows and counts their bytes.
-- Callers take the lock once and keep it through admission or cleanup.
CREATE OR REPLACE FUNCTION appearance_query_cache_lock(p_ttl INTERVAL)
RETURNS BIGINT LANGUAGE plpgsql AS $$
DECLARE
    used BIGINT;
    already_active BOOLEAN;
    activated_at TIMESTAMPTZ;
BEGIN
    SELECT used_bytes, activated INTO STRICT used, already_active
    FROM appearance_query_cache WHERE singleton FOR UPDATE;
    IF NOT already_active THEN
        activated_at := clock_timestamp();
        UPDATE appearance_queries SET expires_at = activated_at + p_ttl
        WHERE expires_at IS NULL;
        SELECT COALESCE(sum(cache_bytes), 0) INTO used FROM appearance_queries;
        UPDATE appearance_query_cache SET used_bytes = used, activated = TRUE WHERE singleton;
    END IF;
    RETURN used;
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
    existing_expiry TIMESTAMPTZ;
    cutoff TIMESTAMPTZ;
BEGIN
    IF payload > p_limit THEN
        RAISE EXCEPTION 'Image reference exceeds the cache limit';
    END IF;
    used := appearance_query_cache_lock(p_ttl);
    cutoff := clock_timestamp();

    -- A parallel request may have stored the same image during inference.
    SELECT id, expires_at INTO existing, existing_expiry FROM appearance_queries
    WHERE image_hash = p_hash AND model_id = p_model AND encoder_identity = p_encoder;
    IF FOUND THEN
        IF existing_expiry > cutoff THEN
            RETURN existing;
        END IF;
        DELETE FROM appearance_queries WHERE id = existing RETURNING used - cache_bytes INTO used;
    END IF;

    used := used - appearance_query_cache_trim(used - (p_limit - payload));
    INSERT INTO appearance_queries (id, image, embedding, model_id, encoder_identity, image_hash, expires_at)
    VALUES (p_id, p_image, p_vector, p_model, p_encoder, p_hash,
            clock_timestamp() + p_ttl);
    UPDATE appearance_query_cache SET used_bytes = used + payload WHERE singleton;
    RETURN p_id;
END;
$$;

CREATE OR REPLACE FUNCTION appearance_query_cache_maintain(p_ttl INTERVAL, p_limit BIGINT, p_batch INTEGER)
RETURNS INTEGER LANGUAGE plpgsql AS $$
DECLARE
    used BIGINT;
    expired_count INTEGER;
    expired_bytes BIGINT;
    cutoff TIMESTAMPTZ;
BEGIN
    used := appearance_query_cache_lock(p_ttl);
    cutoff := clock_timestamp();
    WITH victims AS (
        SELECT id FROM appearance_queries WHERE expires_at <= cutoff
        ORDER BY expires_at, created_at, id LIMIT p_batch
    ), removed AS (
        DELETE FROM appearance_queries q USING victims
        WHERE q.id = victims.id AND q.expires_at <= cutoff RETURNING q.cache_bytes
    )
    SELECT count(*), COALESCE(sum(cache_bytes), 0) INTO expired_count, expired_bytes FROM removed;

    used := used - expired_bytes;
    used := used - appearance_query_cache_trim(used - p_limit);
    UPDATE appearance_query_cache SET used_bytes = used WHERE singleton;
    RETURN expired_count;
END;
$$;

CREATE OR REPLACE FUNCTION appearance_query_cache_renew(p_id UUID, p_ttl INTERVAL)
RETURNS REAL[] LANGUAGE plpgsql AS $$
DECLARE
    cutoff TIMESTAMPTZ;
    resolved REAL[];
BEGIN
    PERFORM 1 FROM appearance_query_cache WHERE singleton FOR SHARE;
    PERFORM 1 FROM appearance_queries WHERE id = p_id FOR UPDATE;
    cutoff := clock_timestamp();
    UPDATE appearance_queries SET expires_at = cutoff + p_ttl
    WHERE id = p_id AND expires_at > cutoff RETURNING embedding INTO resolved;
    RETURN resolved;
END;
$$;

-- Keep the original integer-hours signatures for older backends.
CREATE OR REPLACE FUNCTION appearance_query_cache_lock(p_hours INTEGER)
RETURNS BIGINT LANGUAGE sql AS $$
    SELECT appearance_query_cache_lock(make_interval(hours => p_hours));
$$;

CREATE OR REPLACE FUNCTION appearance_query_cache_admit(
    p_id UUID, p_image BYTEA, p_vector REAL[], p_model TEXT, p_encoder TEXT,
    p_hash BYTEA, p_hours INTEGER, p_limit BIGINT
) RETURNS UUID LANGUAGE sql AS $$
    SELECT appearance_query_cache_admit(p_id, p_image, p_vector, p_model, p_encoder,
                                       p_hash, make_interval(hours => p_hours), p_limit);
$$;

CREATE OR REPLACE FUNCTION appearance_query_cache_maintain(p_hours INTEGER, p_limit BIGINT, p_batch INTEGER)
RETURNS INTEGER LANGUAGE sql AS $$
    SELECT appearance_query_cache_maintain(make_interval(hours => p_hours), p_limit, p_batch);
$$;

CREATE OR REPLACE FUNCTION appearance_query_cache_renew(p_id UUID, p_hours INTEGER)
RETURNS REAL[] LANGUAGE sql AS $$
    SELECT appearance_query_cache_renew(p_id, make_interval(hours => p_hours));
$$;
