"""Recording registration and durable indexed crop work."""
from datetime import timedelta
import logging
import math
from pathlib import Path
from uuid import UUID, uuid4

from pgvector import HalfVector

from ..core.errors import IngestionCancelled, NotFound, SearchError
from ..core.capture_time import capture_ts
from ..core.upload_time import resolve_start
from ..core.uploads import probe
from .pipeline import check_stop, safe_path

log = logging.getLogger(__name__)


def recorded_at(start, seconds):
    return start + timedelta(seconds=seconds) if start is not None else None


class Library:
    def __init__(self, database, media: Path, pipeline, model, *, window: float, upload_limit: int):
        self.db = database
        self.media = media
        self.pipeline = pipeline
        self.model = model
        self.window = window
        self.upload_limit = upload_limit

    def stage(self, stream, filename, camera, start, zone):
        name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        if not name.lower().endswith(".mp4"):
            raise SearchError("Select an MP4 recording.")
        if not camera.strip() or len(camera) > 256:
            raise SearchError("Enter a camera name of up to 256 characters.")
        if bool(start) != bool(zone):
            raise SearchError("Provide both recorded start time and time zone.")
        if zone:
            try:
                start = resolve_start(start, zone)
            except ValueError as exc:
                raise SearchError(str(exc)) from exc
        key = uuid4()
        path = self.media / f"{key}.mp4"
        total = 0
        try:
            with path.open("xb") as out:
                while chunk := stream.read(1024 * 1024):
                    total += len(chunk)
                    if total > self.upload_limit:
                        raise SearchError("The recording exceeds the upload size limit.")
                    out.write(chunk)
            duration = probe(path)["duration_seconds"]
            if not duration or not math.isfinite(duration) or duration <= 0:
                raise SearchError("The recording needs a positive media duration.")
            legacy = capture_ts(name, 0)
            with self.db.connect() as conn:
                return conn.execute("""
                    INSERT INTO recording (id,camera_key,name,media_path,duration_seconds,
                                           recorded_start,recording_timezone,legacy_start)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    RETURNING id,camera_key,name,duration_seconds,recorded_start,recording_timezone
                """, (key, camera.strip(), name[:255], path.name, duration, start, zone,
                      legacy)).fetchone()
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def start(self, recording_id, signature):
        return self.start_many([recording_id], signature)[0]

    def start_many(self, recording_ids: list[UUID], signature: str):
        """Queue staged recordings together in their submitted order."""
        self.pipeline.require_available()
        ids = list(dict.fromkeys(recording_ids))
        with self.db.connect() as conn, conn.transaction():
            # Lock in a consistent order when two requests contain the same files.
            staged = conn.execute("""
                SELECT id FROM recording WHERE id=ANY(%s) ORDER BY id FOR UPDATE
            """, (ids,)).fetchall()
            if len(staged) != len(ids):
                raise NotFound("Stage every recording before starting ingestion.")
            existing = conn.execute("""
                SELECT * FROM import_job WHERE recording_id=ANY(%s)
            """, (ids,)).fetchall()
            jobs = {row["recording_id"]: row for row in existing}
            previous = None
            for recording_id in ids:
                if recording_id in jobs:
                    continue
                # now() is constant within a transaction. Distinct times keep
                # the existing worker's FIFO ordering for files in this batch.
                job = conn.execute("""
                    WITH admission AS (
                        SELECT greatest(clock_timestamp(), %s::timestamptz + interval '1 microsecond') AS at
                    )
                    INSERT INTO import_job
                        (run_id, recording_id, state, processing_signature, created_at, updated_at)
                    SELECT %s, %s, 'queued', %s, at, at FROM admission
                    RETURNING *
                """, (previous, uuid4(), recording_id, signature)).fetchone()
                jobs[recording_id] = job
                previous = job["created_at"]
            return [jobs[recording_id] for recording_id in ids]

    def status(self):
        with self.db.connect() as conn:
            return {
                "recordings": conn.execute("""
                    SELECT id,camera_key,name,recorded_start,recording_timezone,duration_seconds
                    FROM recording ORDER BY created_at,id
                """).fetchall(),
                "runs": conn.execute("""
                    SELECT j.*,r.name,r.camera_key,r.duration_seconds,
                        count(a.track_key) FILTER (WHERE a.embedding_status='pending') AS pending,
                        count(a.track_key) FILTER (WHERE a.embedding_status='succeeded') AS ready,
                        count(a.track_key) FILTER (WHERE a.embedding_status='failed') AS failed
                    FROM import_job j JOIN recording r ON j.recording_id=r.id
                    LEFT JOIN track_appearance a ON a.run_id=j.run_id
                    GROUP BY j.run_id,r.id ORDER BY j.created_at DESC
                """).fetchall(),
            }

    def stop(self, run_id):
        with self.db.connect() as conn:
            job = conn.execute("""
                UPDATE import_job SET stop_requested=TRUE, updated_at=now(),
                    state=CASE WHEN state='queued' THEN 'stopped' ELSE state END
                WHERE run_id=%s AND (state IN ('queued','indexing','appearance') OR retry_crops)
                RETURNING *
            """, (run_id,)).fetchone()
            if job is None:
                job = conn.execute("SELECT * FROM import_job WHERE run_id=%s", (run_id,)).fetchone()
        if job is None:
            raise NotFound("Import job was not found.")
        return job

    def resume(self, run_id):
        self.pipeline.require_available()
        with self.db.connect() as conn, conn.transaction():
            job = conn.execute("SELECT * FROM import_job WHERE run_id=%s FOR UPDATE", (run_id,)).fetchone()
            if job is None:
                raise NotFound("Import job was not found.")
            if job["state"] not in {"failed", "stopped", "interrupted"} or job["retry_crops"]:
                raise SearchError("Wait for the import to stop before resuming it.")
            self._clear_errors(conn, run_id)
            return conn.execute("""
                UPDATE import_job SET state='queued',stop_requested=FALSE,error=NULL,updated_at=now()
                WHERE run_id=%s RETURNING *
            """, (run_id,)).fetchone()

    def retry(self, source_id):
        with self.db.connect() as conn, conn.transaction():
            run = conn.execute("""
                SELECT run_id,state,index_finished_at FROM import_job
                WHERE recording_id=%s FOR UPDATE
            """, (source_id,)).fetchone()
            if run is None:
                raise NotFound("There is no import for this recording.")
            if run["index_finished_at"] is None or run["state"] in {"queued", "indexing", "appearance"}:
                raise SearchError("Wait for indexing and the active import to finish.")
            count = self._clear_errors(conn, run["run_id"])
            if count:
                conn.execute("UPDATE import_job SET retry_crops=TRUE,stop_requested=FALSE WHERE run_id=%s",
                             (run["run_id"],))
            return count

    @staticmethod
    def _clear_errors(conn, run_id):
        return conn.execute("""
            UPDATE track_appearance SET embedding_status='pending',embedding_error=NULL
            WHERE run_id=%s AND embedding_status='failed'
        """, (run_id,)).rowcount

    def process(self, job, stop):
        run = job["run_id"]
        with self.db.connect() as conn:
            recording = conn.execute("SELECT * FROM recording WHERE id=%s", (job["recording_id"],)).fetchone()
            if not job["index_finished_at"]:
                self._index(conn, recording, run, stop)
            try:
                while True:
                    self._embed_pending(conn, run, stop)
                    check_stop(stop)
                    if self._finish_import(conn, recording, job):
                        break
            finally:
                if job["retry_crops"]:
                    conn.execute("UPDATE import_job SET retry_crops=FALSE,updated_at=now() WHERE run_id=%s", (run,))

    def _index(self, conn, recording, run, stop):
        self._discard_unindexed_crops(conn, run)
        try:
            captured = self.pipeline.capture(
                safe_path(self.media, recording["media_path"]), run, recording["duration_seconds"], stop,
                lambda pts: conn.execute("UPDATE import_job SET decoded_seconds=%s,updated_at=now() WHERE run_id=%s",
                                         (pts, run)),
                on_crops=lambda crops: self.stage_crops(conn, recording, run, crops))
            check_stop(stop)
            self._save_index(conn, recording, run, captured)
        except Exception:
            try:
                self._discard_unindexed_crops(conn, run)
            except Exception:
                log.exception("Could not discard unfinished crop staging for %s", run)
            raise

    def _discard_unindexed_crops(self, conn, run):
        # A restarted decoder assigns track IDs again. Drafts without a
        # committed index belong to the previous capture attempt.
        with conn.transaction():
            drafts = conn.execute("""
                DELETE FROM track_appearance a USING import_job j
                WHERE a.run_id=j.run_id AND j.run_id=%s AND j.index_finished_at IS NULL
                RETURNING a.crop_path
            """, (run,)).fetchall()
            conn.execute("""
                DELETE FROM track t USING import_job j
                WHERE t.run_id=j.run_id AND j.run_id=%s AND j.index_finished_at IS NULL
            """, (run,))
        for draft in drafts:
            try:
                safe_path(self.pipeline.root, draft["crop_path"]).unlink(missing_ok=True)
            except (OSError, ValueError):
                log.warning("Could not remove an unfinished crop for %s", run, exc_info=True)

    def stage_crops(self, conn, recording, run, crops):
        """Publish newer best sightings and invalidate their old vectors atomically."""
        with conn.transaction():
            if conn.execute("""
                SELECT run_id FROM import_job WHERE run_id=%s AND recording_id=%s
                AND state IN ('indexing','appearance') AND NOT stop_requested FOR UPDATE
            """, (run, recording["id"])).fetchone() is None:
                raise IngestionCancelled("Processing was stopped.")
            for crop in crops:
                conn.execute("INSERT INTO track VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (run, crop.key, crop.label))
                conn.execute("""
                    INSERT INTO track_appearance
                      (run_id,track_key,crop_path,crop_px,crop_revision,best_ts,recorded_at,media_seconds)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (run_id,track_key) DO UPDATE SET
                        crop_path=EXCLUDED.crop_path,crop_px=EXCLUDED.crop_px,
                        crop_revision=EXCLUDED.crop_revision,best_ts=EXCLUDED.best_ts,
                        recorded_at=EXCLUDED.recorded_at,media_seconds=EXCLUDED.media_seconds,
                        embedding_status='pending',embedding=NULL,model_id=NULL,embedding_error=NULL
                    WHERE EXCLUDED.crop_revision > track_appearance.crop_revision
                      AND EXCLUDED.crop_px > track_appearance.crop_px
                """, (run, crop.key, crop.path, crop.pixel_height, crop.version, crop.stamp,
                      recorded_at(recording["recorded_start"], crop.at), crop.at))

    def _finish_import(self, conn, recording, job):
        run = job["run_id"]
        with conn.transaction():
            # Serialize completion with publication of a new crop revision.
            progress = conn.execute("""
                SELECT decoded_seconds,stop_requested FROM import_job WHERE run_id=%s FOR UPDATE
            """, (run,)).fetchone()
            if progress["stop_requested"]:
                raise IngestionCancelled("Processing was stopped.")
            totals = conn.execute("""
                SELECT count(*) FILTER (WHERE embedding_status='succeeded') AS ready,
                       count(*) FILTER (WHERE embedding_status='pending') AS pending,
                       count(*) FILTER (WHERE embedding_status='failed') AS failed
                FROM track_appearance WHERE run_id=%s
            """, (run,)).fetchone()
            if totals["pending"]:
                return False
            if totals["failed"]:
                raise SearchError("Some Appearance crops failed. Restore the files and retry.")
            if not job["retry_crops"]:
                conn.execute("UPDATE import_job SET state='completed',updated_at=now() WHERE run_id=%s", (run,))
                start = recording["recorded_start"]
                if start and progress["decoded_seconds"] > 0:
                    conn.execute("""
                        INSERT INTO recording_search_coverage
                            (id,recording_id,start_utc,end_utc,appearance_signature,appearance_count)
                        VALUES (%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (recording_id,start_utc,end_utc,appearance_signature) DO NOTHING
                    """, (uuid4(), recording["id"], start, recorded_at(start, progress["decoded_seconds"]),
                          job["processing_signature"], totals["ready"]))
            return True

    def _save_index(self, conn, recording, run, capture):
        start, legacy = recording["recorded_start"], recording["legacy_start"]
        with conn.transaction():
            if not conn.execute("""
                UPDATE import_job SET index_finished_at=now(),state='appearance',decoded_seconds=%s,updated_at=now()
                WHERE run_id=%s AND NOT stop_requested
            """, (capture.end, run)).rowcount:
                raise IngestionCancelled("Processing was stopped.")
            for at, keys in sorted(capture.windows.items()):
                end = min(at + self.window, capture.end)
                if end <= at:
                    continue
                # Index clock tracks when this window occurred during decoding.
                clip = conn.execute("""
                    INSERT INTO clip(run_id,indexed_at,recorded_at,legacy_capture_at,media_start,media_end)
                    VALUES (%s,%s,%s,%s,%s,%s) RETURNING id
                """, (run, capture.indexed_times[at], recorded_at(start, at), recorded_at(legacy, at), at, end)).fetchone()
                for key in sorted(keys & capture.crops.keys()):
                    conn.execute("INSERT INTO clip_track VALUES (%s,%s,%s)", (run, clip["id"], key))

    def _embed_pending(self, conn, run, stop):
        while True:
            check_stop(stop)
            batch = conn.execute("""
                SELECT * FROM track_appearance WHERE run_id=%s AND embedding_status='pending'
                ORDER BY crop_px DESC,track_key LIMIT 4
            """, (run,)).fetchall()
            if not batch:
                return
            self.embed_batch(conn, batch, stop)

    def embed_batch(self, conn, batch, stop):
        from PIL import Image

        rows, paths = [], []
        for row in batch:
            try:
                path = safe_path(self.pipeline.root, row["crop_path"])
                with Image.open(path) as picture:
                    picture.verify()
            except (OSError, ValueError):
                self._finish_crop(conn, row, error="Crop unavailable. Restore it and retry appearance.")
            else:
                rows.append(row)
                paths.append(path)
        if not rows:
            return
        check_stop(stop)
        vectors = self.model.embed_crops(paths)
        check_stop(stop)
        with conn.transaction():
            # Match the lock order in stage_crops when publishing a batch.
            if conn.execute("""
                SELECT run_id FROM import_job WHERE run_id=%s AND NOT stop_requested FOR UPDATE
            """, (rows[0]["run_id"],)).fetchone() is None:
                raise IngestionCancelled("Processing was stopped.")
            for row, vector in zip(rows, vectors, strict=True):
                self._finish_crop(conn, row, vector=vector)

    def _finish_crop(self, conn, row, *, vector=None, error=None):
        embedding = HalfVector(vector).to_text() if vector is not None else None
        model = self.model.encoder().model_id if vector is not None else None
        return conn.execute("""
            UPDATE track_appearance SET embedding_status=%s, embedding=%s::halfvec,model_id=%s,embedding_error=%s
            WHERE run_id=%s AND track_key=%s AND crop_revision=%s AND crop_path=%s AND embedding_status='pending'
        """, ("failed" if error else "succeeded", embedding, model, error, row["run_id"], row["track_key"],
              row["crop_revision"], row["crop_path"])).rowcount
