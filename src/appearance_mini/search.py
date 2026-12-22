"""Scoped crop ranking, reference photos, and evidence lookup."""
from datetime import datetime
import logging
from types import SimpleNamespace
from typing import Literal
from uuid import UUID

import numpy as np
from pgvector import HalfVector
from psycopg.rows import tuple_row
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..core import folding
from ..core.appearance import DEFAULT_MODEL
from ..core.appearance_references import AppearanceReferences, IncompatibleImage, CLEANUP_BATCH
from ..core.errors import NotFound, Unavailable
from ..core.search import _pca

log = logging.getLogger(__name__)
CLOCKS = {"recorded": "c.recorded_at", "ingest": "c.indexed_at", "capture": "c.legacy_capture_at"}


class IndexedQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attributes: list[str] = Field(default_factory=list, max_length=32)
    appearance_image_id: UUID | None = None
    recording_id: UUID | None = None
    camera_key: str | None = Field(default=None, max_length=256)
    since: datetime | None = None
    until: datetime | None = None
    clock: Literal["recorded", "ingest", "capture"] = "recorded"
    top_k: int = Field(default=20, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=100000)
    exact: bool = False
    fold: bool = True

    @model_validator(mode="after")
    def validate_query(self):
        self.attributes = [value.strip() for value in self.attributes if value.strip()]
        if bool(self.attributes) == bool(self.appearance_image_id):
            raise ValueError("Enter an appearance description or choose one reference photo.")
        if any(len(value) > 512 for value in self.attributes):
            raise ValueError("Each appearance phrase must fit in 512 characters.")
        for value in (self.since, self.until):
            if value is not None and ((value.utcoffset() is None) != (self.clock == "capture")):
                raise ValueError("Choose a time appropriate for the selected clock.")
        if self.since is not None and self.until is not None and self.since > self.until:
            raise ValueError("The end of the search scope must follow its start.")
        return self


def scope(query: IndexedQuery):
    filters, parameters = [], []
    if query.recording_id:
        filters.append("r.id=%s")
        parameters.append(query.recording_id)
    if query.camera_key:
        filters.append("r.camera_key=%s")
        parameters.append(query.camera_key)
    if query.since is not None:
        filters.append(f"{CLOCKS[query.clock]} >= %s")
        parameters.append(query.since)
    if query.until is not None:
        filters.append(f"{CLOCKS[query.clock]} <= %s")
        parameters.append(query.until)
    return " AND ".join(filters) or "TRUE", parameters


class ReferenceStore(AppearanceReferences):
    def _maintain_available(self):
        try:
            with self.service.db.connect() as conn:
                conn.row_factory = tuple_row
                conn.execute("SET statement_timeout='10s'")
                return self.maintain(conn) == CLEANUP_BATCH
        except Exception:
            log.exception("Appearance Mini reference cleanup failed")
            return False


class IndexedSearch:
    def __init__(self, database, model, ttl_seconds, max_bytes):
        self.db = database
        self.model = model
        self.appearance_images = ReferenceStore(self, ttl_seconds=ttl_seconds, max_bytes=max_bytes)

    @property
    def appearance(self):
        return self.model.encoder()

    def _conn(self):
        conn = self.db.connector.get()
        if conn is None:
            raise Unavailable("Appearance Mini's database is unavailable.")
        return conn

    def available(self):
        with self.db.connect() as conn:
            ready = conn.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM track_appearance a JOIN clip_track ct USING(run_id,track_key)
                    WHERE a.embedding IS NOT NULL
                ) AS ready
            """).fetchone()["ready"]
        if not ready:
            return False
        try:
            return self.appearance is not None
        except Unavailable:
            return False

    @staticmethod
    def _check_appearance_index(conn):
        ready, incompatible = conn.execute("""
            SELECT EXISTS (
                SELECT 1 FROM track_appearance a JOIN clip_track ct USING(run_id,track_key)
                WHERE a.embedding IS NOT NULL
            ), EXISTS (
                SELECT 1 FROM track_appearance a WHERE a.embedding IS NOT NULL AND a.model_id IS DISTINCT FROM %s
            )
        """, (DEFAULT_MODEL,)).fetchone()
        if incompatible:
            raise IncompatibleImage("Indexed crops use a different appearance model. Use a compatible index.")
        if not ready:
            raise Unavailable("Appearance search needs indexed object crops.")

    def _vector(self, query, *, renew):
        if query.appearance_image_id:
            values = self.appearance_images.vector(query.appearance_image_id, renew=renew)
        else:
            self._check_appearance_index(self._conn())
            values = self.appearance.embed_texts(query.attributes).cpu().numpy().mean(axis=0)
        return HalfVector(values).to_text()

    def _rank(self, query, *, renewal=True, objects=False):
        where, parameters = scope(query)
        vector = self._vector(query, renew=renewal)
        candidates = query.offset + query.top_k + 1
        if query.fold and not objects:
            candidates *= 3
        limit = max(candidates * 10, 200)
        with self.db.connect() as conn, conn.transaction():
            if query.exact or parameters:
                # For narrow scopes rank the eligible set exhaustively. A
                # capped ANN scan over the entire corpus can starve this set.
                conn.execute("SET LOCAL enable_indexscan=off")
            else:
                conn.execute("SET LOCAL hnsw.iterative_scan='strict_order'")
            counts = conn.execute(f"""
                WITH scoped AS (
                    SELECT DISTINCT ct.run_id,ct.track_key
                    FROM clip c JOIN import_job j USING(run_id) JOIN recording r ON r.id=j.recording_id
                    JOIN clip_track ct ON ct.clip_id=c.id WHERE {where}
                )
                SELECT count(*) AS tracked,count(a.embedding) AS embedded FROM scoped s
                LEFT JOIN track_appearance a USING(run_id,track_key)
            """, parameters).fetchone()
            rows = conn.execute(f"""
                WITH eligible AS MATERIALIZED (
                    SELECT c.*, r.id AS recording_id,r.name,r.camera_key
                    FROM clip c JOIN import_job j USING(run_id) JOIN recording r ON r.id=j.recording_id
                    WHERE {where}
                ), scoped AS MATERIALIZED (
                    SELECT DISTINCT ct.run_id,ct.track_key FROM clip_track ct JOIN eligible e ON e.id=ct.clip_id
                ), candidates AS MATERIALIZED (
                    SELECT a.*, -(a.embedding <#> %s::halfvec) AS score
                    FROM track_appearance a
                    WHERE a.embedding IS NOT NULL AND EXISTS (
                        SELECT 1 FROM scoped s WHERE a.run_id=s.run_id AND a.track_key=s.track_key)
                    ORDER BY a.embedding <#> %s::halfvec LIMIT %s
                ), representative AS (
                    SELECT DISTINCT ON (a.run_id,a.track_key)
                        e.*,a.track_key,a.media_seconds,a.score,t.object_class,a.embedding::text AS vector
                    FROM candidates a JOIN clip_track ct USING(run_id,track_key)
                    JOIN eligible e ON e.id=ct.clip_id JOIN track t ON t.run_id=a.run_id AND t.track_key=a.track_key
                    ORDER BY a.run_id,a.track_key,
                        abs(extract(epoch FROM CASE WHEN e.recorded_at IS NOT NULL AND a.recorded_at IS NOT NULL
                            THEN e.recorded_at-a.recorded_at ELSE e.indexed_at-a.best_ts END)),e.id
                ), best AS (
                    SELECT DISTINCT ON (id) * FROM representative ORDER BY id,score DESC,track_key
                )
                SELECT * FROM {"representative" if objects else "best"}
                ORDER BY score DESC,id,track_key LIMIT %s
            """, [*parameters, vector, vector, limit, candidates]).fetchall()
        return rows, counts

    def results(self, query, *, timeline=False, renew=True):
        rows, counts = self._rank(query, renewal=renew and not timeline)
        if query.fold:
            views = [SimpleNamespace(id=r["id"], run_id=r["run_id"], stream_id=r["recording_id"],
                                     clip_start=r["media_start"], clip_end=r["media_end"]) for r in rows]
            grouped = folding.fold_overlapping(views)
            by_id = {r["id"]: r for r in rows}
            rows = [dict(by_id[representative.id], folded_ids=[h.id for h in others])
                    for representative, others in grouped]
        page = rows[query.offset:query.offset + query.top_k]
        for row in page:
            row.pop("vector", None)
        if timeline:
            page.sort(key=lambda row: (row[CLOCKS[query.clock].split(".")[1]] is None,
                                       row[CLOCKS[query.clock].split(".")[1]] or datetime.min, row["id"]))
        return {"hits": page, "approximate": not query.exact and not scope(query)[1], "more": len(rows) > query.offset + query.top_k,
                "coverage": counts}

    def projection(self, query):
        rows, counts = self._rank(query, renewal=False, objects=True)
        if not rows:
            return {"points": [], "coverage": counts}
        matrix = np.asarray([HalfVector.from_text(row.pop("vector")).to_list() for row in rows], dtype=np.float32)
        coords, _variance = _pca(matrix, 2)
        for item, coords_row in zip(rows, coords, strict=True):
            item["x"], item["y"] = map(float, coords_row)
        return {"points": rows, "coverage": counts}

    def crop(self, clip_id, track_key):
        with self.db.connect() as conn:
            item = conn.execute("""
                SELECT a.crop_path FROM clip_track ct JOIN track_appearance a USING(run_id,track_key)
                WHERE ct.clip_id=%s AND ct.track_key=%s
            """, (clip_id, track_key)).fetchone()
        if item is None:
            raise NotFound("This clip does not contain that crop.")
        return item["crop_path"]

    def clip_recording(self, clip_id):
        with self.db.connect() as conn:
            item = conn.execute("""
                SELECT r.media_path,c.media_start,r.duration_seconds
                FROM clip c JOIN import_job j USING(run_id) JOIN recording r ON r.id=j.recording_id
                WHERE c.id=%s
            """, (clip_id,)).fetchone()
        if item is None:
            raise NotFound("The clip is unavailable.")
        return item
