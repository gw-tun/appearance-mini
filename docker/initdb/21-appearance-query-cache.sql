-- Uploaded references are a bounded cache, separate from the indexed crops.
CREATE TABLE IF NOT EXISTS appearance_queries (
    id UUID PRIMARY KEY,
    image BYTEA NOT NULL CHECK (octet_length(image) <= 5242880),
    embedding REAL[] NOT NULL CHECK (cardinality(embedding) > 0),
    model_id TEXT NOT NULL,
    encoder_identity TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- NULL identifies references made before cache activation. Their grace
-- period starts when the backend first runs with the configured duration.
ALTER TABLE appearance_queries
    ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS image_hash BYTEA,
    ADD COLUMN IF NOT EXISTS cache_bytes BIGINT GENERATED ALWAYS AS
        (octet_length(image)::BIGINT + 4::BIGINT * cardinality(embedding)) STORED;

CREATE UNIQUE INDEX IF NOT EXISTS appearance_queries_content
    ON appearance_queries (image_hash, model_id, encoder_identity);
CREATE INDEX IF NOT EXISTS appearance_queries_expiry
    ON appearance_queries (expires_at, created_at, id);

CREATE TABLE IF NOT EXISTS appearance_query_cache (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    used_bytes BIGINT NOT NULL DEFAULT 0 CHECK (used_bytes >= 0),
    activated BOOLEAN NOT NULL DEFAULT FALSE
);
INSERT INTO appearance_query_cache (singleton) VALUES (TRUE) ON CONFLICT DO NOTHING;

-- Called with the accounting row locked exclusively. Renewal shares that
-- lock, so eviction order cannot go stale while the victims are selected.
CREATE OR REPLACE FUNCTION appearance_query_cache_trim(p_bytes BIGINT)
RETURNS BIGINT LANGUAGE plpgsql AS $$
DECLARE
    victim RECORD;
    victims UUID[] := ARRAY[]::UUID[];
    removed_bytes BIGINT := 0;
BEGIN
    IF p_bytes <= 0 THEN
        RETURN 0;
    END IF;
    FOR victim IN
        SELECT id, cache_bytes FROM appearance_queries ORDER BY expires_at, created_at, id
    LOOP
        victims := array_append(victims, victim.id);
        removed_bytes := removed_bytes + victim.cache_bytes;
        EXIT WHEN removed_bytes >= p_bytes;
    END LOOP;
    DELETE FROM appearance_queries WHERE id = ANY(victims);
    RETURN removed_bytes;
END;
$$;

-- First activation assigns deadlines to legacy rows and counts their bytes.
-- Callers take the lock once and keep it through admission or cleanup.
CREATE OR REPLACE FUNCTION appearance_query_cache_lock(p_hours INTEGER)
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
        UPDATE appearance_queries SET expires_at = activated_at + make_interval(hours => p_hours)
        WHERE expires_at IS NULL;
        SELECT COALESCE(sum(cache_bytes), 0) INTO used FROM appearance_queries;
        UPDATE appearance_query_cache SET used_bytes = used, activated = TRUE WHERE singleton;
    END IF;
    RETURN used;
END;
$$;

CREATE OR REPLACE FUNCTION appearance_query_cache_admit(
    p_id UUID, p_image BYTEA, p_vector REAL[], p_model TEXT, p_encoder TEXT,
    p_hash BYTEA, p_hours INTEGER, p_limit BIGINT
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
    used := appearance_query_cache_lock(p_hours);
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
            clock_timestamp() + make_interval(hours => p_hours));
    UPDATE appearance_query_cache SET used_bytes = used + payload WHERE singleton;
    RETURN p_id;
END;
$$;

CREATE OR REPLACE FUNCTION appearance_query_cache_maintain(p_hours INTEGER, p_limit BIGINT, p_batch INTEGER)
RETURNS INTEGER LANGUAGE plpgsql AS $$
DECLARE
    used BIGINT;
    expired_count INTEGER;
    expired_bytes BIGINT;
    cutoff TIMESTAMPTZ;
BEGIN
    used := appearance_query_cache_lock(p_hours);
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

CREATE OR REPLACE FUNCTION appearance_query_cache_renew(p_id UUID, p_hours INTEGER)
RETURNS REAL[] LANGUAGE plpgsql AS $$
DECLARE
    cutoff TIMESTAMPTZ;
    resolved REAL[];
BEGIN
    PERFORM 1 FROM appearance_query_cache WHERE singleton FOR SHARE;
    PERFORM 1 FROM appearance_queries WHERE id = p_id FOR UPDATE;
    cutoff := clock_timestamp();
    UPDATE appearance_queries SET expires_at = cutoff + make_interval(hours => p_hours)
    WHERE id = p_id AND expires_at > cutoff RETURNING embedding INTO resolved;
    RETURN resolved;
END;
$$;
