"""HTTP boundary for the Appearance Mini browser and fixture runner."""
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import FastAPI, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from ..api.routes import _fail, _save_image
from ..core.errors import CoreError, NotFound, SearchError
from ..core.playback import PlaybackService
from .pipeline import safe_path
from .search import IndexedQuery


class StagedRecording(BaseModel):
    upload_id: UUID


class ImportRequest(BaseModel):
    inputs: list[StagedRecording] = Field(min_length=1)


class SearchJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, str_strip_whitespace=True)
    submission_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    camera_key: str = Field(alias="channel_id", min_length=1, max_length=256)
    start_utc: AwareDatetime
    end_utc: AwareDatetime
    query: str = Field(min_length=1, max_length=512)

    @model_validator(mode="after")
    def interval(self):
        if not timedelta(0) < self.end_utc - self.start_utc <= timedelta(days=31):
            raise ValueError("Select a positive recording interval of up to 31 days.")
        return self


def create_app(database, library, indexed, on_demand, worker, signature, previews: Path, *, demo=None):
    playback = PlaybackService(previews)
    photos = indexed.appearance_images

    @asynccontextmanager
    async def lifespan(_app):
        with database.own_instance():
            worker.start()
            try:
                photos.start_cleanup()
                yield
            finally:
                await run_in_threadpool(worker.close)
                await run_in_threadpool(photos.stop_cleanup)
                database.connector.close()

    app = FastAPI(title="Appearance Mini", lifespan=lifespan)

    @app.exception_handler(CoreError)
    async def core_error(_request, exc):
        err = _fail(exc)
        return JSONResponse({"detail": err.detail}, status_code=err.status_code, headers=err.headers)

    @app.exception_handler(psycopg.OperationalError)
    async def database_error(_request, _exc):
        return JSONResponse({"detail": "Appearance Mini's database is unavailable."}, status_code=503)

    @app.get("/capabilities")
    def capabilities():
        result = {"attributes": indexed.available()}
        if demo is not None:
            result["demo"] = demo.info
        return result

    @app.post("/demo/load", status_code=202)
    def load_demo():
        if demo is None:
            raise NotFound("Start Appearance Mini in demo mode to load the sample.")
        result = demo.load(library, signature)
        worker.wake()
        return result

    @app.post("/uploads", status_code=201)
    def upload(file: UploadFile, camera_key: Annotated[str, Form()] = "local",
               recorded_start: Annotated[str | None, Form()] = None,
               recording_timezone: Annotated[str | None, Form()] = None,
               staged: bool = True):
        if demo is not None:
            raise SearchError("Demo mode uses the bundled recording. Use CUDA mode to import other MP4s.")
        if not staged:
            raise SearchError("Stage the recording before starting ingestion.")
        return library.stage(file.file, file.filename, camera_key, recorded_start, recording_timezone)

    @app.get("/ingestion")
    def ingestion():
        return library.status()

    @app.post("/ingestion/runs", status_code=202)
    def start_import(body: ImportRequest):
        inputs = [recording.upload_id for recording in body.inputs]
        runs = library.start_many(inputs, signature)
        worker.wake()
        # Keep the existing response for single-file clients.
        return runs[0] if len(inputs) == 1 else {"runs": runs}

    @app.post("/ingestion/runs/{run_id}/stop", status_code=202)
    def stop_import(run_id: UUID):
        result = library.stop(run_id)
        worker.cancel(run_id)
        return result

    @app.post("/ingestion/runs/{run_id}/resume", status_code=202)
    def resume_import(run_id: UUID):
        result = library.resume(run_id)
        worker.wake()
        return result

    @app.post("/appearance/{source_id}/retry")
    def retry_crops(source_id: UUID):
        count = library.retry(source_id)
        worker.wake()
        return {"retried": count}

    @app.post("/search/appearance-images")
    async def upload_photo(request: Request):
        return await _save_image(request, photos.save, "Appearance")

    @app.get("/search/appearance-images/{reference_id}")
    def photo_metadata(reference_id: UUID):
        photos.record(reference_id)
        return photos.metadata(reference_id)

    @app.get("/search/appearance-images/{reference_id}/image")
    def photo_image(reference_id: UUID):
        return Response(photos.image(reference_id), media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    @app.post("/search")
    def search(query: IndexedQuery):
        return indexed.results(query)

    @app.post("/search/seek/{clip_id}")
    def seek_result(clip_id: int, query: IndexedQuery):
        ranked = indexed.results(query.model_copy(update={"top_k": 500, "offset": 0}), timeline=False, renew=False)
        for rank, hit in enumerate(ranked["hits"]):
            if hit["id"] == clip_id or clip_id in hit.get("folded_ids", ()):
                return {"id": hit["id"], "offset": rank // query.top_k * query.top_k}
        raise NotFound("This clip is outside the ranked result window.")

    @app.post("/search/map")
    def search_map(query: IndexedQuery):
        return indexed.projection(query)

    @app.post("/timeline/lanes")
    def timeline(query: IndexedQuery):
        return indexed.results(query, timeline=True)

    @app.get("/clips/{clip_id}/tracks/{track_key}/crop")
    def saved_crop(clip_id: int, track_key: int):
        path = safe_path(library.pipeline.root, indexed.crop(clip_id, track_key))
        if not path.is_file():
            return Response(status_code=204, headers={"X-No-Crop": "file missing or storage inaccessible",
                                                      "Cache-Control": "no-store"})
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, no-cache"})

    @app.get("/clips/{clip_id}/recording")
    def clip_video(clip_id: int, start: Annotated[float | None, Query(ge=0, allow_inf_nan=False)] = None):
        item = indexed.clip_recording(clip_id)
        at = item["media_start"] if start is None else start
        if at >= item["duration_seconds"]:
            raise NotFound("This moment is outside the recording.")
        return preview(item["media_path"], at)

    @app.post("/search/jobs", status_code=202)
    def start_search(body: SearchJobRequest):
        job_id = on_demand.start(body, signature)
        worker.wake()
        return on_demand.snapshot(job_id, None)

    @app.get("/search/jobs/{job_id}")
    def job_snapshot(job_id: UUID, response: Response, minimum_score: str | None = None,
                     offset: Annotated[int, Query(ge=0, le=100000)] = 0,
                     limit: Annotated[int, Query(ge=1, le=50)] = 50):
        response.headers["Cache-Control"] = "no-store"
        return on_demand.snapshot(job_id, minimum_score, offset, limit)

    @app.post("/search/jobs/{job_id}/stop", status_code=202)
    def stop_search(job_id: UUID):
        on_demand.stop(job_id)
        worker.cancel(job_id)
        return on_demand.snapshot(job_id, None)

    @app.get("/search/jobs/{job_id}/observations/{observation_id}/{kind}")
    def observation_media(job_id: UUID, observation_id: UUID, kind: str):
        if kind not in {"thumbnail", "video"}:
            raise NotFound("Unknown search evidence kind.")
        with database.connect() as conn:
            row = conn.execute("""
                SELECT a.crop_path,a.media_seconds,r.media_path
                FROM on_demand_observations a JOIN recording r ON r.id=a.recording_id
                WHERE a.job_id=%s AND a.id=%s AND a.state='ready'
            """, (job_id, observation_id)).fetchone()
        if row is None:
            raise NotFound("This evidence is unavailable for this search.")
        if kind == "video":
            return preview(row["media_path"], row["media_seconds"])
        path = safe_path(library.pipeline.root, row["crop_path"])
        if not path.is_file():
            raise NotFound("The observation crop is unavailable.")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    def preview(media_path, at):
        path = playback.get(safe_path(library.media, media_path), at, 8.0)
        return FileResponse(path, media_type="video/mp4",
                            headers={"Cache-Control": "no-store", "X-Media-Start": str(at)})

    return app
