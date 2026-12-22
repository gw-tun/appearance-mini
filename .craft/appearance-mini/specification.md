# Appearance Mini: find tracked objects in recordings by description or photo

Revision 1, confirmed from Draft 1. Appearance Mini tests the pinned Appearance model against known objects in local MP4 recordings. It preserves the indexed text and photo search and the on-demand text workflow from Semantic VA at `1bfab2a`, using one shared crop-embedding worker. See the companion [data model](data-model.md).

**Goal**

- **Prepare footage:** As an operator, I want to import a recording and see whether its object crops are ready, so that I can search it and recover any failed work. — G1
- **Find an appearance:** As a reviewer, I want to search indexed recordings with a description or a reference photo, so that I can find objects that look like my query. — G2
- **Verify a match:** As a reviewer, I want to inspect the matching crop and play the original footage, so that I can verify where and when the object appeared. — G3
- **Search unindexed footage:** As a reviewer, I want to start a text search from a camera and recording interval, so that I can see matches as the footage is processed. — G4
- **Test appearance model:** As a model evaluator, I want to inspect the scores and playback evidence for known objects searched by description or reference photo, so that I can verify the model through the original Appearance workflow. — G5

**Specification**

*Ingestion*

- **Stage recording:** An operator stages a local MP4 before starting its Import job. (Prepare footage G1) — S1
- **Recording time:** An operator can supply the Recording's start time and time zone so results can be shown on the recorded clock. (Prepare footage G1, Verify a match G3) — S2
- **Best crop:** For each confirmed Track saved during indexing, the Import job retains the first valid Crop at the greatest rounded detection height in source pixels. A Crop is valid when it measures at least four pixels on each side after clipping to the frame. (Prepare footage G1, Verify a match G3) — S3
- **Embedding phase:** After a Recording is indexed, an operator sees Embedding appearance and separate counts for ready, pending and failed Crops. (Prepare footage G1) — S4
- **Completion gate:** An Import job becomes Completed after the Recording finishes indexing and its current Crop work has no pending or failed items. (Prepare footage G1) — S5
- **Recover pending crops:** After a restart, an operator sees unfinished work resume for the indexed Recording from its retained Crops. (Prepare footage G1) — S6
- **Retry failed crops:** An operator selects Retry appearance for a Recording to requeue its failed Crops using retained files. (Prepare footage G1) — S7
- **Current crop only:** If a Crop is replaced while work on its previous version is in flight, the Track is searchable again only after the replacement is ready. (Prepare footage G1, Find an appearance G2) — S8

- **Stop import:** An operator can stop an active Import job while retaining the Recording and any completed indexing. (Prepare footage G1) — S9
- **Resume import:** An operator can resume a stopped, interrupted or failed Import job. The job reuses its completed indexing and finishes its remaining Crop work. (Prepare footage G1) — S10

*Indexed Search*

- **Availability:** Search exposes Appearance when an encoder is available and the library has linked indexed Crops. When unavailable, the input explains what Appearance needs and prevents submitting it. (Find an appearance G2) — S11
- **Query modes:** A reviewer chooses Describe appearance for one editable phrase or Match a photo for one Reference photo. Switching preserves each completed draft during the visit and Search submits the active mode. (Find an appearance G2) — S12
- **Reopen query:** Reopening an indexed search link restores the submitted Appearance query and its Search scope, including clock selection when time bounds are set. A link from an older text search with several phrases retains those phrases until the reviewer edits or clears them. (Find an appearance G2) — S13
- **Exclusive query input:** When a caller submits both nonblank phrases and a Reference photo in a single Appearance query, Search reports the conflict, runs no ranking and leaves the Reference photo unchanged. (Find an appearance G2) — S14
- **Upload photo:** A reviewer can submit one still JPEG or PNG of up to 5 MiB and 20 million decoded pixels. A multi-picture camera JPEG uses its first picture. An invalid upload reports the problem and adds no Reference photo. (Find an appearance G2) — S15
- **Retainable preview:** After an accepted Reference photo is ready, the reviewer sees an orientation-corrected preview with at most 1,280 pixels on either side and source metadata removed. (Find an appearance G2) — S16
- **Upload pending state:** A reviewer can submit the active photo draft once its upload succeeds. A server upload failure shows an error and keeps the draft blocked until the reviewer clears or replaces the photo. Selecting a file above 5 MiB shows a size error before upload. Switching away abandons an in-flight upload and protects the active draft from late completion. (Find an appearance G2) — S17
- **Reference lifetime:** Search accepts a live Reference photo. A compatible search that uses it extends its expiry by the configured duration, including a search that finds zero matches. Preview, metadata and diagnostic views leave expiry alone. The default duration is 24 hours. (Find an appearance G2) — S18
- **Identical photo reuse:** Reuploading the same oriented pixels with the same encoder while the Reference photo is live returns the same reference and extends its expiry without taking more cache space. (Find an appearance G2) — S19
- **Reference cache limit:** When there is insufficient cache space, admission evicts Reference photos in earliest-expiry order until the new reference fits. A failed admission leaves previously stored references available. The default budget is 1,000,000,000 bytes. (Find an appearance G2) — S20
- **Invalid reference:** A missing or expired Reference photo prompts the reviewer to upload again. A reference made in an incompatible appearance space or used with an incompatible Crop index returns a compatibility error without ranking or renewing the reference. (Find an appearance G2) — S21
- **Scope first:** When a reviewer limits Search scope to recordings or time bounds, Search uses recorded time by default, with indexed time and legacy filename time available as alternatives. It considers eligible Tracks before cutting the candidate list. (Find an appearance G2) — S22
- **Object ranking:** Search orders eligible Tracks by appearance similarity to the description or Reference photo. For a multi-phrase Appearance query, one Crop receives its mean similarity to all phrases. (Find an appearance G2, Test appearance model G5) — S23
- **Representative clip:** Search represents each selected Track with its eligible Clip nearest the Crop time. A Clip matched by several Tracks receives the strongest of their scores. (Find an appearance G2, Verify a match G3, Test appearance model G5) — S24
- **Search outcomes:** A reviewer sees a ranked result window or an empty-results message for a completed search. The view reports approximate ranking when applicable and distinguishes unavailable search and incomplete crop coverage from zero matching results. (Find an appearance G2) — S25

*Result evidence*

- **Inspect result:** A reviewer opens a result to inspect its Recording, time, similarity and stored Crop. If the underlying Crop image is missing, the view identifies that evidence as unavailable. (Verify a match G3) — S26
- **Play result:** A reviewer plays the source Recording at the result's media position. (Verify a match G3) — S27
- **Timeline view:** A reviewer can browse indexed matches on a timeline and preview a selected Clip under the same Appearance query and Search scope. (Verify a match G3) — S28
- **Appearance map:** A reviewer can change the Vector map to Appearance · objects, inspect a projected Track's Crop and use Seek in results to open its Clip in Results where the service can locate it. (Verify a match G3) — S29

*On-demand Search*

- **Start from interval:** A reviewer starts an On-demand search with one camera, a positive recording interval of up to 31 days and a nonblank description of up to 512 characters. An invalid request explains the problem and starts no job. (Search unindexed footage G4) — S30
- **Unavailable recording interval:** If the local library cannot supply part of the requested interval, Search identifies the missing interval before admission and creates no job. (Search unindexed footage G4) — S31
- **Reuse compatible coverage:** An On-demand search reuses completed compatible Coverage and processes the requested portions whose appearance work is missing. The reused Crops are ranked against the current description. (Search unindexed footage G4) — S32
- **Repeat submission:** Retrying the same submission with the same inputs opens the existing On-demand search. Changing inputs under the same submission returns an error explaining that the submission was used for a different search. The existing job stays available. (Search unindexed footage G4) — S33
- **Progressive matches:** While an On-demand search processes recordings, the reviewer sees progress and ranked Observations as each Recording's final Crops become ready. (Search unindexed footage G4, Verify a match G3) — S34
- **Similarity cutoff:** A reviewer filters ready Observations by a minimum similarity from −1 to 1, shows all scores, or restores the configured default without processing the Recording again. (Search unindexed footage G4) — S35
- **On-demand evidence:** A reviewer opens a ranked Observation to see its Crop and the source Recording near the media position of the match. (Search unindexed footage G4, Verify a match G3) — S36
- **Stop or fail:** When an On-demand search is stopped, interrupted or fails, the reviewer sees its outcome and can still inspect the Observations published so far. (Search unindexed footage G4) — S37
- **Drain before completion:** An On-demand search becomes Completed after the requested recording work and all pending Observations finish successfully. (Search unindexed footage G4) — S38

**Acceptance Criteria**

- **Largest valid sighting:** Confirmed Track 7 has fully in-frame crops measuring 60×90, 65×100 and 70×100 at 8, 10 and 12 seconds, then a clipped crop of 3×120. The evidence Crop is the one at 10 seconds. A later detection whose pre-clipping height is 125 and whose valid clipped Crop is 90 pixels tall replaces it. (Best crop S3) — A1
- **Repair and resume:** A two-Crop import loses one JPEG. On restart, its ready Crop stays ready. The other Crop reports failure and the job cannot complete. Restoring the JPEG and selecting Retry appearance requeues the failed Crop. Resuming the failed Import job then reaches Completed with its existing index. (Embedding phase S4, Completion gate S5, Recover pending crops S6, Retry failed crops S7, Resume import S10) — A2
- **Stale result race:** Crop revision 1 is being encoded when revision 2 replaces it. Finishing revision 1 does not make the Track searchable. Finishing revision 2 does. (Current crop only S8) — A3
- **Switch query draft:** Enter “red backpack,” switch to photo, then upload a JPEG and search. The link restores the photo and selected recording. Before leaving the form, switching back to text still shows “red backpack.” Sending both in one request returns a validation error and does not renew the reference. (Query modes S12, Reopen query S13, Exclusive query input S14) — A4
- **Photo boundary:** A valid still PNG at exactly 5,242,880 bytes and 20,000,000 decoded pixels is accepted when the encoder and cache are available. An image at 5,242,881 bytes or 20,000,001 pixels is refused. An animated PNG is refused even within both limits. (Upload photo S15) — A5
- **Sanitized preview:** A 2,000×1,000 JPEG bearing an orientation that rotates it 90 degrees and embedded location data returns a 640×1,280 portrait preview with location metadata removed. (Retainable preview S16) — A6
- **Abandoned upload:** Start a photo upload, switch to Describe appearance before it returns, then let the upload succeed. Search submits only the visible text, and switching back to photo does not select the abandoned upload. (Query modes S12, Upload pending state S17) — A7
- **Renew through search:** At default duration, a photo admitted at 09:00 is still live for a search at 08:00 the next day, even with no matching Clips. Its new expiry is 08:00 the following day. Previewing it at 08:30 does not move that deadline. At the deadline an otherwise valid query asks for a new upload. (Reference lifetime S18, Invalid reference S21) — A8
- **Concurrent identical upload:** Two uploads of the same oriented pixels under the same encoder return the same live reference. The cache accounts for one preview and one stored vector. (Identical photo reuse S19, Reference cache limit S20) — A9
- **Atomic eviction:** With a 300 KiB test budget and two 100 KiB references expiring at 10:00 and 11:00, a 150 KiB admission evicts the 10:00 reference. If that admission fails while writing, both old references remain available through their original expiry. (Reference cache limit S20) — A10
- **Model conflict:** A photo reference produced by encoder revision A is searched after switching to revision B. Search requests a compatible reference and does not return ranks or extend the deadline. The same refusal to rank applies if indexed Crops use a different model. (Invalid reference S21) — A11
- **Scope and representative:** A stronger match on Camera B cannot displace a result scoped to Camera A. On Camera A, a Track with a Crop at 10 seconds appears in Clips at 8 and 11 seconds. If both qualify, its representative is the 11-second Clip. If only the 8-second Clip qualifies, that Clip represents it. (Scope first S22, Representative clip S24) — A12
- **Same object phrases:** In one Clip, Crop X scores 0.8 and 0.2 against two saved phrases and Crop Y scores 0.1 and 0.7. The Clip's Appearance score from those Crops is 0.50. (Object ranking S23, Representative clip S24) — A13
- **Play at offset:** Open a result for a Crop whose matching segment is 12 seconds into `sample.mp4`. Playback seeks to that segment and the stored Crop is available as separate evidence. (Inspect result S26, Play result S27) — A14
- **Range limits:** For a known camera, 31 days and a nonblank 512-character query are accepted if acquisition is ready. A zero-length interval, 31 days plus one second, or a 513-character description is refused before a job is created. (Start from interval S30) — A15
- **Only missing footage:** For a request spanning 09:00 to 09:10, a recording with compatible completed coverage from 09:00 to 09:05 supplies the first half. The search schedules only 09:05 to 09:10 for analysis and ranks both halves against the current description. Changing the description on a new search over the completed interval can change the ranking without reprocessing it. (Reuse compatible coverage S32) — A16
- **Stop with evidence:** A search publishes one Observation from the first of two recording parts, then the reviewer stops before the second finishes. It shows Stopped and the first Observation remains playable. (Progressive matches S34, On-demand evidence S36, Stop or fail S37) — A17
- **Wait for the crop:** The last recording part finishes decoding with one Observation pending. The search still shows work in progress. When the final Observation is ready, it becomes Completed. (Drain before completion S38) — A18

- **Stop during embedding:** One recording has finished indexing, with two Crops ready and one pending. Stop the Import job before the pending result is written. The job shows Stopped. Resume it and confirm the existing index is used and the remaining Crop is embedded. (Stop import S9, Resume import S10) — A19
- **Filter saved scores:** With ready observations at 0.71 and 0.42 and a configured default of 0.50, the default shows the 0.71 match. Set the minimum to 0.80 to hide both, choose Show all scores to see both, then reset to show the 0.71 match again. The recorded footage is processed once. (Similarity cutoff S35) — A20

- **Local recording gap:** A camera has recordings from 09:00 to 09:05 only. Requesting 09:00 to 09:10 reports that 09:05 to 09:10 is unavailable and leaves the job list unchanged. (Unavailable recording interval S31) — A21

**Domain Model**

```mermaid
erDiagram
    RECORDING ||--o{ IMPORT_JOB : enters
    IMPORT_JOB ||--o{ TRACK : detects
    IMPORT_JOB ||--o{ CLIP : indexes
    TRACK }o--o{ CLIP : appears_in
    TRACK ||--o| CROP : retains
    SEARCH_SCOPE ||--o{ APPEARANCE_QUERY : limits
    REFERENCE_PHOTO o|--o{ APPEARANCE_QUERY : informs
    RECORDING ||--o{ COVERAGE : supplies
    ON_DEMAND_SEARCH ||--o{ OBSERVATION : publishes
    RECORDING ||--o{ OBSERVATION : provides
```

- **Recording:** Original footage with a stable media timeline. Any supplied recorded start and zone locate that timeline on the recording clock. (Stage recording S1, Recording time S2, Play result S27) — D1
- **Import job:** Work that indexes a Recording and readies its current Crops. It reports completion only after both stages succeed. (Embedding phase S4, Completion gate S5, Recover pending crops S6, Retry failed crops S7, Stop import S9, Resume import S10) — D2
- **Track:** A confirmed object trajectory. Its identity is local to its tracking run and it may appear in several Clips. (Best crop S3, Representative clip S24, Appearance map S29) — D3
- **Crop:** Image evidence of a Track at its best eligible sighting. At most one version is current and only that version can supply the Track's Appearance score. (Best crop S3, Current crop only S8, Inspect result S26) — D4
- **Clip:** A time window in one Recording. Its Tracks are the objects observed in that window. (Representative clip S24, Play result S27, Timeline view S28) — D5
- **Appearance query:** A ranking request using either description phrases or a Reference photo, inside one Search scope. (Query modes S12, Reopen query S13, Exclusive query input S14, Object ranking S23) — D6
- **Reference photo:** A temporary, selectable photo query. It can be used while live and compatible with the search's appearance space. (Upload photo S15, Reference lifetime S18, Identical photo reuse S19, Invalid reference S21) — D7
- **Search scope:** The source, time bounds and chosen clock that identify eligible footage for an Appearance query. Recorded time is the default. (Reopen query S13, Scope first S22) — D8
- **On-demand search:** A text-only job for a camera and requested recording interval. It owns its progress, Observations and terminal outcome. (Start from interval S30, Unavailable recording interval S31, Repeat submission S33, Stop or fail S37, Drain before completion S38) — D9
- **Coverage:** A completed Recording interval with compatible appearance work available for reuse. Its span reflects the footage processed. (Reuse compatible coverage S32) — D10
- **Observation:** The indexed evidence of one selected crop version for an On-demand search. Only ready Observations appear in its ranked matches. (Progressive matches S34, On-demand evidence S36, Stop or fail S37) — D11

**Technical Design**

*Runtime and boundaries*

- **Browser and API:** Reuse the React/Next.js TypeScript browser and Python/FastAPI service boundary. Keep staged media, compatibility decisions and valid job transitions owned by the service. *Why:* the browser needs actionable progress and previews while both search paths must observe the same durable state. (Stage recording S1, Embedding phase S4, Reopen query S13, Progressive matches S34) — T1
- **Media and tracking:** Preserve resident finite-file decode and detection with ByteTrack, source-resolution crop extraction and a shared bounded post-index worker. The parity deployment uses the existing CUDA ingest path. *Why:* the selected frame, track identity and wait-for-embeddings step determine the evidence users see. (Best crop S3, Completion gate S5, Current crop only S8, Progressive matches S34) — T2
- **Pinned appearance space:** Use the existing PyTorch SigLIP 2 NaFlex model `google/siglip2-so400m-patch16-naflex` at revision `cc24074f717b612951c2dead130904ab9b65a81e` with its processor for normalized 1,152-dimensional text and image vectors. Encode the full oriented reference pixels, retain model provenance and average legacy phrase vectors without renormalizing the mean. *Why:* indexed Crops and both query types need comparable scores in the same appearance space. (Invalid reference S21, Object ranking S23, Same object phrases A13) — T3

*Data and retrieval*

- **Durable evidence store:** Keep job state, revisions, scope metadata and vectors in PostgreSQL with pgvector. Store original media and Crop JPEGs under separate managed storage roots, referenced by relative path and media offset. Write results only against the Crop revision that was read. *Why:* crop recovery and playback must survive restart, and a late write must never publish a superseded crop. (Recover pending crops S6, Retry failed crops S7, Current crop only S8, Play result S27) — T4
- **Scoped crop retrieval:** Keep the pgvector inner-product object cut over eligible Tracks, bounded by `max(10 × candidate limit, 200)`. Use the nearest eligible Clip by recorded time when available on both sides, otherwise compare indexing timestamps, with Clip ID as the tie-breaker. Retain default clip folding and the approximate-index disclosure. Map samples are independently projected. *Why:* scoping before the cut protects narrow searches, and one Track should not fill the result window with repeated sighting Clips. (Scope first S22, Representative clip S24, Search outcomes S25, Appearance map S29) — T5
- **Transactional photo cache:** Use the existing UUID reference, sanitized preview and vector cache lifecycle. Publish identity, preview, vector and accounting in one admission transaction. Deduplicate by oriented-pixel digest plus encoder identity. Keep admission, renewal and expiry synchronized with physical cleanup. *Why:* reusable search links need a stable reference while concurrent admissions and expiry must yield predictable availability. (Reopen query S13, Reference lifetime S18, Identical photo reuse S19, Reference cache limit S20) — T6
- **Job-owned observations:** Keep on-demand request identity, coverage and results separate from the permanent indexed query. Use the shared capture and appearance worker with an on-demand result adapter and a staged local-recording provider. *Why:* a reviewer needs progressive and partial results, and retries must not submit duplicate recording work. (Reuse compatible coverage S32, Repeat submission S33, Progressive matches S34, Stop or fail S37) — T7

**Current workflow audit**

| Entry or branch | Current behavior at the reviewed commit | Mini project |
| --- | --- | --- |
| Add ingestion → upload → start | Stage video, associate optional recording start and zone, index finite sources, drain detection and clip writes, run post-index Appearance, expose progress and distinct crop retry and job resume controls. JPEGs may live on a separate shared root. | Existing workflow carried over for local MP4. Shared-drive configuration is outside first release. |
| Appearance indexing | Capture from confirmed ByteTrack detections, save the tallest eligible crop, embed after the file, version-guard writes, recover pending work. The offline indexer needs the separate embedding CLI. The automatic recovery sweep targets completed finite recordings. | Resident path carried over. Offline and live input adapters are outside first release. |
| Search → Object Search | Describe appearance or Match a photo. Scene can be combined; ReID is a separate object-selection path using separate vectors. Active query and scope serialize into the link. Photo references use a bounded, expiring cache. | Appearance input, reference lifecycle and reopen behavior carried over. Other signals and ReID stay outside first release. |
| Retrieve → inspect | Search scopes before the object cut, chooses representative Clips and renders Results, Timeline and Vector map. Clip evidence resolves original media offsets separately from recorded and indexed timestamps. | Indexed evidence journey carried over. |
| Map and timeline | A map point can seek its Clip in Results. Current timeline preview uses the same control with a no-op action. Map samples and ranks can differ from list results. The photo map has wording and ranked-offset quirks. | Carry over preview and map-to-results navigation. Current incidental UI gaps are excluded from acceptance. |
| Search → On-demand | Camera, interval and text create a background job. Compatible coverage is reused and ranked against the new query. The similarity cutoff can be changed on saved matches. Appearance-only processing runs detection and final-crop embedding without scene embeddings. Progress and saved matches remain available through stop or failure. | Appearance-only path carried over using registered local recordings. SVMP export/download, Scene and Combined modes stay outside first release. |
| Other entry points | Offline backfills, batch and agent tools, public library APIs and optional ReID can use some of the same evidence. | Browser journeys and their backing endpoints define first release. |

**Interface commitments**

Reuse the existing Appearance interface shapes where these operations cross the browser/API boundary (Browser and API T1, Transactional photo cache T6, Job-owned observations T7).

| Operation | Contract |
| --- | --- |
| Stage and import | `POST /uploads?staged=true`, then `POST /ingestion/runs`. Monitor the Import job via `GET /ingestion`. The Import job uses `POST /ingestion/runs/{run_id}/stop` and `/resume`. `POST /appearance/{source_id}/retry` requeues failed crops. |
| Save and reopen photo | `POST /search/appearance-images` with exactly one multipart `image` part returns `{id}`. `GET /search/appearance-images/{id}` reads metadata. The `/image` suffix reads the JPEG preview. Keep `ai` in the search link. |
| Search and evidence | `POST /search` accepts `attributes` or `appearance_image_id`. Reuse the rule adapter for scoped ranked results and the map and timeline adapters for evidence views. Crop media uses `GET /clips/{clip_id}/tracks/{track_key}/crop`, with 204 for a known but unavailable JPEG and 404 for an unknown clip-track association. |
| Photo errors | Malformed upload returns 400. Oversize returns 413. Expired, evicted or missing reference returns 404. Incompatible reference or index returns 409. An unavailable encoder, index check or cache operation returns 503. A query containing both Appearance modes returns 422. |
| On-demand search | `POST /search/jobs` returns an accepted job. Poll `GET /search/jobs/{id}` with optional `minimum_score`, stop with `POST /search/jobs/{id}/stop`, and serve result media from the job's observation endpoints. |

**Build plan**

1. **Import and track.** Start with one consented local MP4 and a known nonzero object sighting. Stage the video, preserve its clocks, save selected crops, and prove pending/retry/revision behavior with controlled worker fixtures. (Stage recording S1 through Resume import S10)
2. **Index and rank.** Import two recordings into a disposable pgvector database. Prove scope-before-cut, representative Clip selection and shared text/photo space with controlled vectors. Run the pinned SigLIP checkpoint against an indexed crop reuploaded as a photo and expect a dot product greater than 0.99 before storage quantization, the existing real-model fixture threshold. (Scope first S22, Object ranking S23, Representative clip S24)
3. **Complete indexed browser journey.** Add the two query modes, cache lifecycle, link reopen, results, crop inspection, playback, Timeline and Vector map. Test an expired link, cancellation of an upload, and a real media seek with a nonzero offset. (Query modes S12 through Invalid reference S21, Inspect result S26 through Appearance map S29)
4. **Complete on-demand browser journey.** Register camera/time metadata for two local recordings, reuse one completed interval, process the uncovered interval, and test both successful drain and a stop after the first published match. (Start from interval S30 through Drain before completion S38)

**Model verification**

Use a known crop from the footage as a photo query and run a description query against the same labeled fixture. Record the checkpoint revision, query, expected object, returned rank and similarity, and source playback offset. For the same-crop photo check, use Semantic VA's existing threshold of a dot product greater than 0.99 between the two model outputs before storage quantization. Use the reviewer's inspection of the ranked clips to assess the text query. (Test appearance model G5, Object ranking S23, Representative clip S24, Play result S27, Pinned appearance space T3)

**Out of scope**

- Additional input providers and operations for first release, including live streams, SVMP export/download, a manual backfill CLI, multi-host storage and production deployment. Managed local MP4s provide the footage.
- ReID candidate detection, person and vehicle identity models, and persistent identity results. Appearance provides visual similarity against the best tracked crop.
- Whole-scene ranking, scene/appearance fusion, predicate and rule editing, stream-group administration, agent/MCP commands, and other Semantic VA workflows. Recording/time scope remains available.
- Production-data migration, existing Semantic VA link compatibility across deployments, authentication and multi-tenant administration. Revision 1 assumes a new local instance operated by one reviewer.

**Sources**

- Developer confirmation. “Confirm Draft 1. Save the Appearance Mini specification and data model as final. the goal is to test the model” The confirmed revision states model testing as its purpose and uses the model fixture and evidence workflow already in Draft 1. (Test appearance model G5, Object ranking S23, Representative clip S24, Pinned appearance space T3)

- Conversation. The user asked to check the entire Appearance workflow and plan a similar mini project following that workflow. The proposal preserves the indexed and on-demand Appearance paths and uses a local MP4 library. No mini-project decision record or prior mini-project specification was supplied. All labels are new. (G1–G4)
- Existing ingest. Staging, recording time, detector drain, best crop selection, revision resets, recovery, stage status and retry. [IngestionPanel](../../web/src/components/IngestionPanel.tsx#L74) · [Ingestion coordinator](../../src/core/ingestion.py#L390) · [Stop and resume](../../src/core/ingestion.py#L504) · [Detection and crop selection](../../src/core/detect.py#L734) · [Appearance worker](../../src/core/appearance_work.py#L110) · [Embedding revisions](../../docker/initdb/24-embedding-revisions.sql#L6) · [Crop storage and recovery](../../README.md#L150). (S1–S10, A1–A3, A19, D1–D4, T2, T4)
- Existing indexed input. Capability mount, draft switching, query link and request validation. [Search form](../../web/src/components/SearchForm.tsx#L185) · [Appearance input](../../web/src/components/AppearanceInput.tsx#L84) · [Link state](../../web/src/lib/plan.ts#L285) · [Scope clocks](../../web/src/components/SearchForm.tsx#L660) · [Request validation](../../src/core/models.py#L596) · [Encoder mount](../../src/core/appearance.py#L44) · [Form regressions](../../web/tests/appearance-image.test.mjs#L221). (S11–S14, S17, A4, A7, D6, D8)
- Existing reference lifetime and format. Upload bounds, preview, API errors, compatibility validation, deadlines, concurrent cache accounting and byte limits. [Reference service](../../src/core/appearance_references.py#L15) · [Appearance routes](../../src/api/routes.py#L350) · [Index compatibility](../../src/core/search.py#L1111) · [Cache settings](../../src/config.py#L250) · [Cache duration and accounting](../../docker/initdb/22-appearance-cache-duration.sql#L62) · [Reupload SQL](../../docker/initdb/23-appearance-cache-reupload-renewal.sql#L1) · [Reference integration fixtures](../../tests/test_appearance_image_integration.py#L313). (S15–S21, A5–A11, D7, T6)
- Existing ranking and evidence. Scoped object cut, representative clip, result coverage, map and playback. [Ranking leg](../../src/core/legs.py#L192) · [Text vector mean](../../src/core/search.py#L893) · [Result metadata](../../src/core/search.py#L1582) · [Results page](../../web/src/app/search/page.tsx#L681) · [Crop route](../../src/api/routes.py#L533) · [Clip preview](../../web/src/components/ClipPreview.tsx#L248) · [Map and Results seek](../../web/src/components/ResultTabs.tsx#L80) · [Timeline preview](../../web/src/components/ResultTimeline.tsx#L420) · [Map controls](../../web/src/components/VectorMap.tsx#L166) · [Real-model and playback fixture](../../tests/test_appearance_image_integration.py#L210). (S22–S29, A12–A14, D3–D6, D8, T3–T5)
- Existing on-demand workflow. Validation, idempotent admission, coverage reuse, pending/terminal transitions, retained results and evidence. [Job inputs and validation](../../src/core/on_demand_search.py#L44) · [Admission and coverage planning](../../src/core/on_demand_search.py#L204) · [Result publication](../../src/core/on_demand_search.py#L423) · [Terminal logic](../../src/core/on_demand_search.py#L484) · [Job routes](../../src/api/routes.py#L941) · [Ranking reused crops](../../src/core/on_demand_store.py#L394) · [On-demand UI and cutoff](../../web/src/components/OnDemandSearch.tsx#L219) · [Coverage regressions](../../tests/test_on_demand_search.py#L861). (S30–S38, A15–A18, A20–A21, D9–D11, T7)
- Existing runtime. [Web stack](../../web/package.json#L11) · [Backend dependencies](../../requirements.in#L1) · [Model family](../../src/core/appearance.py#L31) · [Pinned checkpoint and processor](../../src/core/appearance.py#L91) · [Capture and search device split](../../README.md#L859) · [Indexed crop schema](../../docker/initdb/06-appearance.sql#L10) · [On-demand schema](../../docker/initdb/23-on-demand-search.sql#L4). (T1–T7)
- Author's design for Revision 1. Use a fresh single-operator instance, locally registered MP4s, and the existing runtime and interface families. Translate the existing acquisition-unavailable response into a missing local interval with no job admitted. Preserve both Appearance paths while narrowing the media providers and adjacent search signals. The companion model proposes a compact schema for this boundary. (S1, S30–S38, T1–T7, Out of scope)
- Open deployment dependency. Verify the target CUDA host, detector and pinned SigLIP checkpoint, and provision disposable pgvector plus known playable MP4 fixtures before the real-model and browser acceptance checks. A CPU-only target would require a separate ingest implementation decision. This affects real execution and playback verification, across Test appearance model G5, Best crop S3, Object ranking S23, Play result S27 and Progressive matches S34.
- Audit verification. On the reviewed commit, 125 backend tests passed and 20 real-boundary checks were skipped for missing isolated pgvector, model or live browser fixtures. All 15 Appearance web checks passed. The first backend run hit macOS `/var` versus `/private/var` root mismatch in the on-demand thumbnail test. A rerun with a canonical temporary root passed. The mini playback checks should exercise the configured storage root and a nonzero offset. [Storage check](../../src/core/storage.py#L195) · [On-demand thumbnail test](../../tests/test_on_demand_search.py#L341). (S26–S27, S34–S36)
