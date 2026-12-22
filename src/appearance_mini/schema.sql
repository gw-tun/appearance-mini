CREATE TABLE IF NOT EXISTS recording (
    id UUID PRIMARY KEY,
    camera_key TEXT NOT NULL,
    name TEXT NOT NULL,
    media_path TEXT NOT NULL UNIQUE,
    duration_seconds DOUBLE PRECISION NOT NULL CHECK (duration_seconds > 0),
    recorded_start TIMESTAMPTZ,
    recording_timezone TEXT,
    legacy_start TIMESTAMP,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((recorded_start IS NULL) = (recording_timezone IS NULL))
);

CREATE TABLE IF NOT EXISTS import_job (
    run_id UUID PRIMARY KEY,
    recording_id UUID NOT NULL UNIQUE REFERENCES recording(id),
    state TEXT NOT NULL CHECK (state IN ('queued','indexing','appearance','completed','stopped','interrupted','failed')),
    processing_signature TEXT NOT NULL,
    index_finished_at TIMESTAMPTZ,
    decoded_seconds DOUBLE PRECISION NOT NULL DEFAULT 0 CHECK (decoded_seconds >= 0),
    stop_requested BOOLEAN NOT NULL DEFAULT FALSE,
    retry_crops BOOLEAN NOT NULL DEFAULT FALSE,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS track (
    run_id UUID NOT NULL REFERENCES import_job(run_id),
    track_key BIGINT NOT NULL,
    object_class TEXT NOT NULL,
    PRIMARY KEY (run_id, track_key)
);

CREATE TABLE IF NOT EXISTS clip (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES import_job(run_id),
    indexed_at TIMESTAMPTZ NOT NULL,
    recorded_at TIMESTAMPTZ,
    legacy_capture_at TIMESTAMP,
    media_start DOUBLE PRECISION NOT NULL CHECK (media_start >= 0),
    media_end DOUBLE PRECISION NOT NULL CHECK (media_end > media_start),
    UNIQUE (run_id, id),
    UNIQUE (run_id, media_start)
);

CREATE TABLE IF NOT EXISTS clip_track (
    run_id UUID NOT NULL,
    clip_id BIGINT NOT NULL,
    track_key BIGINT NOT NULL,
    PRIMARY KEY (run_id, clip_id, track_key),
    FOREIGN KEY (run_id,clip_id) REFERENCES clip(run_id,id) ON DELETE CASCADE,
    FOREIGN KEY (run_id,track_key) REFERENCES track(run_id,track_key)
);
CREATE INDEX IF NOT EXISTS mini_clip_track_lookup ON clip_track(run_id,track_key);

CREATE TABLE IF NOT EXISTS track_appearance (
    run_id UUID NOT NULL,
    track_key BIGINT NOT NULL,
    crop_path TEXT NOT NULL,
    crop_px INTEGER NOT NULL CHECK (crop_px >= 4),
    crop_revision INTEGER NOT NULL CHECK (crop_revision > 0),
    best_ts TIMESTAMPTZ NOT NULL,
    recorded_at TIMESTAMPTZ,
    media_seconds DOUBLE PRECISION NOT NULL CHECK (media_seconds >= 0),
    embedding_status TEXT NOT NULL DEFAULT 'pending' CHECK (embedding_status IN ('pending','succeeded','failed')),
    embedding HALFVEC(1152),
    model_id TEXT,
    embedding_error TEXT,
    PRIMARY KEY (run_id,track_key),
    FOREIGN KEY (run_id,track_key) REFERENCES track(run_id,track_key),
    CHECK ((embedding_status = 'succeeded') = (embedding IS NOT NULL AND model_id IS NOT NULL)),
    CHECK ((embedding_status = 'failed') = (embedding_error IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS mini_appearance_pending ON track_appearance(run_id,crop_px DESC)
    WHERE embedding_status = 'pending';
CREATE INDEX IF NOT EXISTS mini_appearance_model ON track_appearance(model_id)
    WHERE embedding IS NOT NULL;
CREATE INDEX IF NOT EXISTS mini_appearance_hnsw ON track_appearance USING hnsw (embedding halfvec_ip_ops)
    WHERE embedding IS NOT NULL;

CREATE TABLE IF NOT EXISTS on_demand_jobs (
    id UUID PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT 'local',
    submission_id TEXT NOT NULL,
    signature TEXT NOT NULL,
    camera_key TEXT NOT NULL,
    start_utc TIMESTAMPTZ NOT NULL,
    end_utc TIMESTAMPTZ NOT NULL CHECK (end_utc > start_utc AND end_utc - start_utc <= interval '31 days'),
    query TEXT NOT NULL,
    model_id TEXT NOT NULL,
    query_vector REAL[] CHECK (cardinality(query_vector) = 1152),
    default_minimum_score DOUBLE PRECISION CHECK (default_minimum_score BETWEEN -1 AND 1),
    state TEXT NOT NULL CHECK (state IN ('queued','processing','draining','completed','stopped','failed','interrupted')),
    stop_requested BOOLEAN NOT NULL DEFAULT FALSE,
    revision BIGINT NOT NULL DEFAULT 1,
    progress JSONB NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id,submission_id)
);

CREATE TABLE IF NOT EXISTS recording_search_coverage (
    id UUID PRIMARY KEY,
    recording_id UUID NOT NULL REFERENCES recording(id),
    start_utc TIMESTAMPTZ NOT NULL,
    end_utc TIMESTAMPTZ NOT NULL CHECK (end_utc > start_utc),
    appearance_signature TEXT NOT NULL,
    appearance_job_id UUID REFERENCES on_demand_jobs(id),
    appearance_count BIGINT NOT NULL CHECK (appearance_count >= 0),
    UNIQUE (recording_id,start_utc,end_utc,appearance_signature)
);

CREATE TABLE IF NOT EXISTS on_demand_observations (
    id UUID PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES on_demand_jobs(id),
    recording_id UUID NOT NULL REFERENCES recording(id),
    run_id UUID NOT NULL,
    track_key BIGINT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    recorded_at TIMESTAMPTZ NOT NULL,
    media_seconds DOUBLE PRECISION NOT NULL CHECK (media_seconds >= 0),
    crop_path TEXT NOT NULL,
    object_class TEXT NOT NULL,
    model_id TEXT NOT NULL,
    embedding REAL[] CHECK (cardinality(embedding) = 1152),
    score DOUBLE PRECISION CHECK (score BETWEEN -1 AND 1),
    state TEXT NOT NULL CHECK (state IN ('pending','ready','failed','cancelled')),
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (job_id,recording_id,run_id,track_key,version),
    CHECK ((state = 'ready') = (embedding IS NOT NULL AND score IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS mini_observation_rank ON on_demand_observations(job_id,score DESC)
    WHERE state = 'ready';
