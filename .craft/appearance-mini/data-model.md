# Appearance Mini: data model

Revision 1, paired with [the specification](specification.md). This schema supports the model test in a new local instance. It follows Durable evidence store T4, Scoped crop retrieval T5, Transactional photo cache T6 and Job-owned observations T7. The existing schema is the field and behavior reference. Its full table layout is unnecessary for this instance.

```mermaid
erDiagram
    recording ||--o{ import_job : enters
    import_job ||--o{ track : detects
    import_job ||--o{ clip : indexes
    track ||--o{ clip_track : joins
    clip ||--o{ clip_track : contains
    track ||--o| track_appearance : retains
    appearance_query_cache ||--o{ appearance_queries : accounts_for
    recording ||--o{ recording_search_coverage : supplies
    on_demand_jobs ||--o{ on_demand_observations : owns
    recording ||--o{ on_demand_observations : provides
```

## Recording library

| Record | Fields and keys |
| --- | --- |
| `recording` | `id UUID` PK, `camera_key TEXT`, `name TEXT`, `media_path TEXT`, `duration_seconds DOUBLE PRECISION`, optional `recorded_start TIMESTAMPTZ` and `recording_timezone TEXT` as a pair. |
| `import_job` | `run_id UUID` PK, `recording_id UUID` FK, `state TEXT`, `processing_signature TEXT`, `index_finished_at TIMESTAMPTZ NULL`, `error TEXT NULL`, `created_at TIMESTAMPTZ`, `updated_at TIMESTAMPTZ`. |
| `track` | `run_id UUID` FK, `track_key BIGINT`, `object_class TEXT`. PK `(run_id, track_key)`. |
| `clip` | `id BIGINT` PK, `run_id UUID` FK, `indexed_at TIMESTAMPTZ`, `recorded_at TIMESTAMPTZ NULL`, `legacy_capture_at TIMESTAMP NULL`, `media_start DOUBLE PRECISION`, `media_end DOUBLE PRECISION`. Unique `(run_id, id)`. |
| `clip_track` | `run_id UUID`, `clip_id BIGINT`, `track_key BIGINT`. PK on all three. Composite foreign keys to `clip(run_id, id)` and `track(run_id, track_key)`. |
| `track_appearance` | `run_id UUID`, `track_key BIGINT`, composite PK/FK to `track`. `crop_path TEXT`, `crop_px INTEGER`, `crop_revision INTEGER`, `best_ts TIMESTAMPTZ`, `recorded_at TIMESTAMPTZ NULL`, `media_seconds DOUBLE PRECISION`, `embedding_status TEXT`, `embedding HALFVEC(1152) NULL`, `model_id TEXT NULL`, `embedding_error TEXT NULL`. |

- **`recording`** stores Recording D1. The staging service writes a validated managed media path before admitting import work. Media duration is positive. The optional clock anchors recorded time to a media offset. (Stage recording S1, Recording time S2, Play result S27, Durable evidence store T4)
- **`import_job`** stores Import job D2. The coordinator owns queued, indexing, appearance and terminal states. The indexing receipt is committed before appearance work begins. A completed job has a receipt and no current pending or failed Crop. A crop retry queues failed rows while keeping successful results. A job resume reopens the Import job and reuses its indexing receipt. (Embedding phase S4, Completion gate S5, Recover pending crops S6, Retry failed crops S7, Stop import S9, Resume import S10, Durable evidence store T4)
- **`track`, `clip`, `clip_track`** store Track D3, Clip D5 and their membership. A Clip has nonnegative ordered offsets in one Recording. Membership cannot cross runs. Search can filter by camera or Recording and the selected recorded, indexed or legacy filename clock, resolve candidate Tracks, then pick the nearest eligible Clip. (Scope first S22, Representative clip S24, Scoped crop retrieval T5)
- **`track_appearance`** stores Crop D4. A current row has a positive revision, source height of at least four pixels and a relative path to a readable JPEG when the media is available. Crop replacement publishes its new path and revision and clears the prior vector, model and error together. The worker writes `succeeded` with compatible vector and model, or `failed` with error, only if the expected revision is still current. Pending work remains retryable when a persistence attempt aborts. Index successful rows with inner-product HNSW and index pending rows for recovery. (Best crop S3, Current crop only S8, Inspect result S26, Pinned appearance space T3, Durable evidence store T4, Scoped crop retrieval T5)

## Reference photos and query links

| Record | Fields and keys |
| --- | --- |
| `appearance_queries` | `id UUID` PK, `image BYTEA`, `embedding REAL[1152]`, `model_id TEXT`, `encoder_identity TEXT`, `image_hash BYTEA`, `created_at TIMESTAMPTZ`, `expires_at TIMESTAMPTZ`, derived `cache_bytes BIGINT`. Unique on `(image_hash, model_id, encoder_identity)`. |
| `appearance_query_cache` | `singleton BOOLEAN` PK constrained to true, `used_bytes BIGINT` constrained to zero or more. |
| Submitted search link | Active type inferred from the submitted descriptors or `ai UUID`, plus Recording/camera, time bounds and selected clock. The link holds only one active Appearance query. |

- **`appearance_queries`** stores Reference photo D7. Store the sanitized JPEG and a finite unit vector along with compatible model/processor provenance. Enforce 1,152 vector entries at write time. An expired entry is unreadable before physical cleanup. Preview and metadata reads never update it. A compatible executed search or identical live upload extends expiry. (Retainable preview S16, Reference lifetime S18, Identical photo reuse S19, Invalid reference S21, Pinned appearance space T3, Transactional photo cache T6)
- **`appearance_query_cache`** stores byte accounting for Reference photo D7. Count preview octets plus four bytes per vector entry. An admission installs the new row and accounting together with any required oldest-expiry eviction. Ties sort by creation time then ID. Renewal and eviction share a locking boundary. Failed admission rolls both changes back. (Reference cache limit S20, Atomic eviction A10, Transactional photo cache T6)
- **Submitted search link** represents Appearance query D6 and Search scope D8. Reopening resolves the active photo UUID against the reference cache or loads the submitted text. The link also reads legacy multi-phrase values as one text query. An inactive text or photo draft is session-local to the mounted form. There is no foreign key from a URL to a cache row, so the UI can handle expired links. (Query modes S12, Reopen query S13, Invalid reference S21, Browser and API T1, Transactional photo cache T6)

## On-demand recording search

| Record | Fields and keys |
| --- | --- |
| `on_demand_jobs` | `id TEXT` PK, `owner_id TEXT`, `submission_id TEXT`, `signature TEXT`, `camera_key TEXT`, `start_utc TIMESTAMPTZ`, `end_utc TIMESTAMPTZ`, `query TEXT`, `model_id TEXT`, `query_vector REAL[1152]`, `default_minimum_score DOUBLE PRECISION NULL`, `state TEXT`, `revision BIGINT`, `progress JSONB`, `error TEXT NULL`, `created_at TIMESTAMPTZ`, `updated_at TIMESTAMPTZ`. Unique `(owner_id, submission_id)`. |
| `recording_search_coverage` | `id UUID` PK, `recording_id UUID` FK, `start_utc TIMESTAMPTZ`, `end_utc TIMESTAMPTZ`, `appearance_signature TEXT`, `appearance_job_id TEXT NULL` FK, `appearance_count BIGINT`. Unique `(recording_id, start_utc, end_utc, appearance_signature)`. |
| `on_demand_observations` | `id UUID` PK, `job_id TEXT` FK, `recording_id UUID` FK, `run_id UUID`, `track_key BIGINT`, `version INTEGER`, `recorded_at TIMESTAMPTZ`, `media_seconds DOUBLE PRECISION`, `crop_path TEXT`, `object_class TEXT`, `model_id TEXT`, `embedding REAL[1152] NULL`, `score DOUBLE PRECISION NULL`, `state TEXT`, `error TEXT NULL`, `created_at TIMESTAMPTZ`. Unique `(job_id, recording_id, run_id, track_key, version)`. |

- **`on_demand_jobs`** stores On-demand search D9. Its submission signature binds the camera, description and interval to the submission ID. A retry with the same payload returns the existing job. Admission checks a positive interval no greater than 31 days and a nonblank description no longer than 512 characters. The local provider must be able to supply the requested interval before a job is written. The query vector scores reused Crops. The cutoff only changes the view of ranked observations. Progress and terminal writes are owned by the coordinator. Completed requires recording work complete and no pending or failed Observations. (Start from interval S30, Unavailable recording interval S31, Repeat submission S33, Similarity cutoff S35, Stop or fail S37, Drain before completion S38, Job-owned observations T7)
- **`recording_search_coverage`** stores Coverage D10. Bounds are ordered and anchored to decoded media. Reuse requires the same camera/time intersection and compatible appearance processing. A matching retained recording can supply media even when its appearance work needs recomputing. An interval with unresolved crop work cannot be reused as completed appearance coverage. For a completed interval, link to ready indexed Crops via the Recording and its Import job, or retrieve ready donor Observations through `appearance_job_id`. Use those vectors with the current job's query vector. A donor score remains tied to its original query. (Reuse compatible coverage S32, Only missing footage A16, Job-owned observations T7)
- **`on_demand_observations`** stores Observation D11. Crop path, recording identity and media position identify evidence. Versions are positive. `ready` means a compatible vector and score between −1 and 1 are both available. `pending`, `failed` and `cancelled` observations never rank. A stop or failure preserves previously published ready observations and evidence. There is no foreign key to indexed Track or Clip, since appearance-only analysis can publish without global clip indexing. (Progressive matches S34, On-demand evidence S36, Stop or fail S37, Stop with evidence A17, Job-owned observations T7)

## Write boundaries and compatibility

- Managed source and Crop roots outlive the service process. Persist portable relative paths and validate that resolved evidence belongs within the configured root. Keep the recorded clock separate from playback offsets. (Recording time S2, Play result S27, On-demand evidence S36, Durable evidence store T4)
- Store the current indexed Crop and its revision together. Finalize a worker outcome only against that revision. Stage an on-demand version independently, supersede earlier pending versions and publish its ready score with the compatible vector. (Current crop only S8, Progressive matches S34, Job-owned observations T7)
- The new instance starts without legacy rows. The existing migrations show how legacy vector/error rows map to embedding status and how pre-cache references receive expiry on first activation. Those are reference behavior for the audit. Migrating those records or old links across deployments is outside Revision 1. (Reopen query S13, Durable evidence store T4, Transactional photo cache T6)

## Sources

- Proposed library and membership record layout derived from the current clip/track association and filesystem evidence. The proposal uses direct foreign keys for its smaller library. [Crop schema](../../docker/initdb/06-appearance.sql#L10) · [Crop revision migration](../../docker/initdb/24-embedding-revisions.sql#L6) · [Existing indexed membership join](../../src/core/legs.py#L287).
- Reference cache, size accounting and active-link behavior follow the current contract. [Cache schema](../../docker/initdb/21-appearance-query-cache.sql#L2) · [Expiry](../../docker/initdb/22-appearance-cache-duration.sql#L62) · [Reupload](../../docker/initdb/23-appearance-cache-reupload-renewal.sql#L1) · [Link state](../../web/src/lib/plan.ts#L285).
- On-demand records mirror the existing job, observation and coverage roles. The proposed local provider substitutes registered recordings for export/import artifacts and resolves playback through the Recording relationship. [Job and observation schema](../../docker/initdb/23-on-demand-search.sql#L4) · [Coverage schema](../../docker/initdb/24-recording-search-coverage.sql#L3) · [Coverage and scoring service](../../src/core/on_demand_search.py#L204).
