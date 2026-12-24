"""Job-owned Appearance matches and compatible local interval reuse."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
import math
from uuid import uuid4

from pgvector import HalfVector
from psycopg.types.json import Jsonb
from PIL import Image

from ..core.appearance import DEFAULT_MODEL
from ..core.appearance_references import checked_vector
from ..core.errors import IngestionCancelled, NotFound, SearchError
from ..core.search_results import appearance_score
from .library import recorded_at
from .pipeline import check_stop, safe_path


@dataclass(frozen=True)
class Part:
    recording: dict
    start: datetime
    end: datetime
    covered: bool
    donor: object


def plan_parts(start: datetime, end: datetime, recordings: list[dict], coverage: list[dict]) -> list[Part]:
    spans = [(row["recorded_start"], recorded_at(row["recorded_start"], row["duration_seconds"]), row)
             for row in recordings]
    cuts = {start, end}
    for left, right in [(a, b) for a, b, _ in spans] + [(c["start_utc"], c["end_utc"]) for c in coverage]:
        if left < end and right > start:
            cuts.update((max(start, left), min(end, right)))
    bounds = sorted(cuts)
    parts: list[Part] = []
    for left, right in zip(bounds, bounds[1:]):
        available = [row for a, b, row in spans if a <= left and b >= right]
        if not available:
            raise SearchError(f"No local recording covers {left.isoformat()} to {right.isoformat()}.")
        by_id = {row["id"]: row for row in available}
        saved = next((row for row in coverage if row["recording_id"] in by_id and
                      row["start_utc"] <= left and row["end_utc"] >= right), None)
        source = by_id[saved["recording_id"]] if saved else available[0]
        donor = saved["appearance_job_id"] if saved else None
        if parts and (parts[-1].recording["id"], parts[-1].covered, parts[-1].donor) == (
                source["id"], saved is not None, donor):
            previous = parts.pop()
            left = previous.start
        parts.append(Part(source, left, right, saved is not None, donor))
    return parts


class OnDemand:
    def __init__(self, database, library, query_model, default_minimum):
        self.db = database
        self.library = library
        self.query_model = query_model
        self.default_minimum = default_minimum

    def _plan(self, conn, job):
        recordings = conn.execute("""
            SELECT * FROM recording WHERE camera_key=%s AND recorded_start < %s
                AND recorded_start + make_interval(secs => duration_seconds) > %s
            ORDER BY recorded_start,id
        """, (job["camera_key"], job["end_utc"], job["start_utc"])).fetchall()
        ids = [row["id"] for row in recordings]
        coverage = conn.execute("""
            SELECT * FROM recording_search_coverage
            WHERE recording_id=ANY(%s) AND appearance_signature=%s AND start_utc<%s AND end_utc>%s
            ORDER BY start_utc,end_utc DESC,id
        """, (ids, job["signature"], job["end_utc"], job["start_utc"])).fetchall()
        return plan_parts(job["start_utc"], job["end_utc"], recordings, coverage)

    def start(self, request, signature):
        values = request.model_dump()
        values["start_utc"] = values["start_utc"].astimezone(UTC)
        values["end_utc"] = values["end_utc"].astimezone(UTC)
        submission = values.pop("submission_id")
        fingerprint = json.dumps(values, sort_keys=True, default=str)
        job = dict(values, signature=signature)
        with self.db.connect() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s),0)", (submission,))
            prior = conn.execute("""
                SELECT id,progress FROM on_demand_jobs WHERE owner_id='local' AND submission_id=%s
            """, (submission,)).fetchone()
            if prior:
                if prior["progress"].get("request") != fingerprint:
                    raise SearchError("This submission ID was already used for a different search.")
                return prior["id"]
            parts = self._plan(conn, job)
            if any(not part.covered for part in parts):
                self.library.pipeline.require_available()
            return conn.execute("""
                INSERT INTO on_demand_jobs
                    (id,submission_id,signature,camera_key,start_utc,end_utc,query,model_id,
                     default_minimum_score,state,progress)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'queued',%s) RETURNING id
            """, (uuid4(), submission, signature, job["camera_key"], job["start_utc"], job["end_utc"],
                  job["query"], DEFAULT_MODEL, self.default_minimum,
                  Jsonb({"request": fingerprint, "parts": len(parts), "done": 0}))).fetchone()["id"]

    def stop(self, job_id):
        with self.db.connect() as conn:
            row = conn.execute("""
                UPDATE on_demand_jobs SET stop_requested=TRUE,updated_at=now(),revision=revision+1,
                    state=CASE WHEN state='queued' THEN 'stopped' ELSE state END
                WHERE id=%s AND state IN ('queued','processing','draining') RETURNING id
            """, (job_id,)).fetchone()
            if row is None and not conn.execute("SELECT id FROM on_demand_jobs WHERE id=%s", (job_id,)).fetchone():
                raise NotFound("Search job was not found.")

    def process(self, job, stop):
        with self.db.connect() as conn:
            check_stop(stop)
            encoder = self.query_model.encoder()
            query = checked_vector(encoder.embed_texts([job["query"]]).cpu().numpy()[0], encoder.dim).tolist()
            conn.execute("UPDATE on_demand_jobs SET query_vector=%s WHERE id=%s", (query, job["id"]))
            parts = self._plan(conn, job)
            for index, part in enumerate(parts, start=1):
                check_stop(stop)
                conn.execute("""
                    UPDATE on_demand_jobs SET state='processing',updated_at=now(),revision=revision+1
                    WHERE id=%s
                """, (job["id"],))
                if part.covered:
                    self._reuse(conn, job, part, query, stop)
                else:
                    self._collect(conn, job, part, query, stop)
                conn.execute("""
                    UPDATE on_demand_jobs SET progress=progress || %s,updated_at=now(),revision=revision+1 WHERE id=%s
                """, (Jsonb({"done": index, "parts": len(parts)}), job["id"]))
            check_stop(stop)
            if not conn.execute("""
                UPDATE on_demand_jobs SET state='completed',updated_at=now(),revision=revision+1
                WHERE id=%s AND NOT stop_requested
                  AND NOT EXISTS (SELECT 1 FROM on_demand_observations WHERE job_id=%s AND state IN ('pending','failed'))
            """, (job["id"], job["id"])).rowcount:
                raise IngestionCancelled("Processing was stopped.")

    def _reuse(self, conn, job, part, query, stop):
        bounds = (part.recording["id"], part.start, part.end)
        if part.donor:
            rows = conn.execute("""
                SELECT DISTINCT ON (run_id,track_key) * FROM on_demand_observations
                WHERE recording_id=%s AND recorded_at>=%s AND recorded_at<%s
                  AND job_id=%s AND state='ready' AND model_id=%s
                ORDER BY run_id,track_key,version DESC
            """, (*bounds, part.donor, job["model_id"])).fetchall()
        else:
            rows = conn.execute("""
                SELECT a.run_id,a.track_key,a.crop_revision AS version,a.recorded_at,a.media_seconds,
                       a.crop_path,t.object_class,a.embedding::text AS embedding
                FROM track_appearance a JOIN track t USING(run_id,track_key)
                JOIN import_job j USING(run_id)
                WHERE j.recording_id=%s AND a.recorded_at>=%s AND a.recorded_at<%s
                    AND a.embedding_status='succeeded' AND a.model_id=%s
            """, (*bounds, job["model_id"])).fetchall()
        for row in rows:
            check_stop(stop)
            raw = row["embedding"]
            vector = HalfVector.from_text(raw).to_list() if isinstance(raw, str) else raw
            self._observation(conn, job, part, row, vector, self._score(vector, query))

    def _collect(self, conn, job, part, query, stop):
        library = self.library
        run = uuid4()
        recording = part.recording
        origin = recording["recorded_start"]
        bounds = ((part.start - origin).total_seconds(), (part.end - origin).total_seconds())
        if not conn.execute(
            "UPDATE on_demand_jobs SET progress=progress || %s WHERE id=%s AND NOT stop_requested",
            (Jsonb({"capture_run": str(run)}), job["id"]),
        ).rowcount:
            raise IngestionCancelled("Processing was stopped.")
        capture = library.pipeline.capture(
            safe_path(library.media, recording["media_path"]), run, recording["duration_seconds"], stop,
            lambda at: conn.execute("""
                UPDATE on_demand_jobs SET progress=progress || %s,updated_at=now(),revision=revision+1 WHERE id=%s
            """, (Jsonb({"media_seconds": at, "recording": recording["name"]}), job["id"])),
            interval=bounds, on_crops=lambda crops: self.stage_crops(conn, job, part, run, crops))
        check_stop(stop)
        conn.execute("UPDATE on_demand_jobs SET state='draining',revision=revision+1 WHERE id=%s", (job["id"],))

        while True:
            self._embed_observations(conn, job, run, query, stop)
            check_stop(stop)
            with conn.transaction():
                self._lock_capture(conn, job["id"], run)
                totals = conn.execute("""
                    SELECT count(DISTINCT track_key) FILTER (WHERE state='ready') AS ready,
                           count(*) FILTER (WHERE state='pending') AS pending,
                           count(*) FILTER (WHERE state='failed') AS failed
                    FROM on_demand_observations WHERE job_id=%s AND run_id=%s
                """, (job["id"], run)).fetchone()
                if totals["pending"]:
                    continue
                if totals["failed"]:
                    raise SearchError("Some Appearance crops failed. Partial matches are retained.")
                conn.execute("""
                    INSERT INTO recording_search_coverage
                      (id,recording_id,start_utc,end_utc,appearance_signature,appearance_job_id,appearance_count)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (recording_id,start_utc,end_utc,appearance_signature) DO NOTHING
                """, (uuid4(), recording["id"], recorded_at(origin, capture.start), recorded_at(origin, capture.end),
                      job["signature"], job["id"], totals["ready"]))
                conn.execute("UPDATE on_demand_jobs SET progress=progress - 'capture_run' WHERE id=%s", (job["id"],))
                return

    @staticmethod
    def _lock_capture(conn, job_id, run):
        # Serialize crop replacement with the current interval's drain and
        # coverage receipt. Work for a past interval cannot reopen it.
        if conn.execute("""
            SELECT id FROM on_demand_jobs WHERE id=%s AND NOT stop_requested
              AND state IN ('processing','draining') AND progress->>'capture_run'=%s FOR UPDATE
        """, (job_id, str(run))).fetchone() is None:
            raise IngestionCancelled("Processing was stopped.")

    def stage_crops(self, conn, job, part, run, crops):
        """Give each candidate its own row and close superseded unfinished work."""
        recording = part.recording
        with conn.transaction():
            self._lock_capture(conn, job["id"], run)
            for crop in crops:
                track = (job["id"], recording["id"], run, crop.key)
                if conn.execute("""
                    SELECT 1 FROM on_demand_observations
                    WHERE job_id=%s AND recording_id=%s AND run_id=%s AND track_key=%s AND version >= %s
                    LIMIT 1
                """, (*track, crop.version)).fetchone():
                    continue
                self._observation(conn, job, part, {
                    "run_id": run, "track_key": crop.key, "version": crop.version,
                    "recorded_at": recorded_at(recording["recorded_start"], crop.at),
                    "media_seconds": crop.at, "crop_path": crop.path, "object_class": crop.label,
                })
                # Keep previously published evidence playable. Pending or
                # failed rows for older versions no longer affect the drain.
                conn.execute("""
                    UPDATE on_demand_observations SET state='cancelled',error=NULL
                    WHERE job_id=%s AND recording_id=%s AND run_id=%s AND track_key=%s
                      AND version < %s AND state IN ('pending','failed')
                """, (*track, crop.version))

    def _embed_observations(self, conn, job, run, query, stop):
        library = self.library
        while True:
            check_stop(stop)
            rows = conn.execute("""
                SELECT id,crop_path FROM on_demand_observations WHERE job_id=%s AND run_id=%s AND state='pending'
                ORDER BY id LIMIT 4
            """, (job["id"], run)).fetchall()
            if not rows:
                return
            ids, paths = [], []
            for row in rows:
                try:
                    path = safe_path(library.pipeline.root, row["crop_path"])
                    with Image.open(path) as picture:
                        picture.verify()
                except (OSError, ValueError):
                    conn.execute("""
                        UPDATE on_demand_observations SET state='failed',error='Crop unavailable.'
                        WHERE id=%s AND state='pending'
                    """, (row["id"],))
                else:
                    ids.append(row["id"])
                    paths.append(path)
            if ids:
                vectors = library.model.embed_crops(paths)
                check_stop(stop)
                with conn.transaction():
                    self._lock_capture(conn, job["id"], run)
                    for row_id, vector in zip(ids, vectors, strict=True):
                        # A superseded row keeps its ID but stops being pending.
                        conn.execute("""
                            UPDATE on_demand_observations SET state='ready',embedding=%s,score=%s
                            WHERE id=%s AND state='pending'
                        """, (vector, self._score(vector, query), row_id))

    @staticmethod
    def _score(vector, query):
        # Half-precision inner products can exceed a cosine endpoint by rounding.
        return max(-1.0, min(1.0, appearance_score(vector, query)))

    @staticmethod
    def _observation(conn, job, part, row, vector=None, score=None):
        conn.execute("""
            INSERT INTO on_demand_observations
                (id,job_id,recording_id,run_id,track_key,version,recorded_at,media_seconds,
                 crop_path,object_class,model_id,embedding,score,state)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (job_id,recording_id,run_id,track_key,version) DO NOTHING
        """, (uuid4(), job["id"], part.recording["id"], row["run_id"], row["track_key"], row["version"],
              row["recorded_at"], row["media_seconds"], row["crop_path"], row["object_class"],
              job["model_id"], vector, score, "ready" if vector is not None else "pending"))

    def snapshot(self, job_id, cutoff, offset=0, limit=50):
        with self.db.connect() as conn:
            job = conn.execute("""
                SELECT id,query,camera_key,start_utc,end_utc,state,stop_requested,revision,progress,
                    error,default_minimum_score,created_at,updated_at
                FROM on_demand_jobs WHERE id=%s
            """, (job_id,)).fetchone()
            if job is None:
                raise NotFound("Search job was not found.")
            minimum = score_cutoff(cutoff, job["default_minimum_score"])
            job["progress"].pop("request", None)
            job["progress"].pop("capture_run", None)
            rows = conn.execute("""
                SELECT id,recording_id,track_key,recorded_at,media_seconds,object_class,score
                FROM (
                    SELECT DISTINCT ON (recording_id,run_id,track_key)
                           id,recording_id,track_key,recorded_at,media_seconds,object_class,score
                    FROM on_demand_observations WHERE job_id=%s AND state='ready'
                    ORDER BY recording_id,run_id,track_key,version DESC
                ) latest
                WHERE (%s::float8 IS NULL OR score >= %s)
                ORDER BY score DESC,recorded_at,id LIMIT %s OFFSET %s
            """, (job_id, minimum, minimum, limit + 1, offset)).fetchall()
            counts = conn.execute("""
                SELECT state,count(*) AS count FROM on_demand_observations WHERE job_id=%s GROUP BY state
            """, (job_id,)).fetchall()
            return {**job, "threshold": minimum, "more": len(rows) > limit, "results": rows[:limit],
                    "counts": {item["state"]: item["count"] for item in counts}}


def score_cutoff(raw, default):
    if raw in (None, "default"):
        return default
    if raw == "all":
        return None
    try:
        value = float(raw)
    except (ValueError, TypeError):
        value = math.nan
    if not -1 <= value <= 1:
        raise SearchError("Minimum similarity must be between -1 and 1, or all.")
    return value
