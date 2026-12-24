from datetime import UTC, datetime, timedelta
from io import BytesIO
import os
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from PIL import Image
from pgvector import HalfVector
from psycopg import sql
import torch

from src.appearance_mini.database import Database
from src.appearance_mini.library import Library
from src.appearance_mini.on_demand import OnDemand
from src.appearance_mini.api import SearchJobRequest
from src.appearance_mini.search import IndexedQuery, IndexedSearch
from src.core.appearance import DEFAULT_MODEL
from src.core.errors import NotFound, SearchError


@pytest.fixture
def database():
    dsn = os.environ.get("APPEARANCE_MINI_TEST_DSN")
    if not dsn:
        pytest.skip("Supply a disposable PostgreSQL/pgvector database using APPEARANCE_MINI_TEST_DSN.")
    schema = f"mini_test_{uuid4().hex}"
    db = Database(dsn, schema=schema)
    try:
        with db.own_instance():
            yield db
    finally:
        db.connector.close()
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


def vector(a=1.0, b=0.0):
    return [a, b] + [0.0] * 1150


class TestEncoder:
    __test__ = False
    model_id = DEFAULT_MODEL
    dim = 1152
    processor = SimpleNamespace(image_processor=SimpleNamespace(to_dict=lambda: {"test": True}))
    model = SimpleNamespace(config=SimpleNamespace(_commit_hash="test"))
    image_calls = 0

    def encoder(self):
        return self

    def embed_texts(self, texts):
        return torch.tensor([vector(0, 1) if phrase == "blue" else vector() for phrase in texts])

    def embed_images(self, images):
        self.image_calls += len(images)
        return torch.tensor([vector() for _ in images])


ANCHOR = datetime(2026, 5, 2, 9, tzinfo=UTC)


def seed(conn, camera, *, scope_vector=None, clip_times=(8, 11), source_start=ANCHOR):
    recording, run = uuid4(), uuid4()
    conn.execute("""
        INSERT INTO recording(id,camera_key,name,media_path,duration_seconds,recorded_start,recording_timezone)
        VALUES (%s,%s,%s,%s,60,%s,'UTC')
    """, (recording, camera, f"{camera}.mp4", f"{recording}.mp4", source_start))
    conn.execute("""
        INSERT INTO import_job(run_id,recording_id,state,processing_signature,index_finished_at)
        VALUES (%s,%s,'completed','detector',now())
    """, (run, recording))
    conn.execute("INSERT INTO track VALUES (%s,7,'person')", (run,))
    conn.execute("""
        INSERT INTO track_appearance(run_id,track_key,crop_path,crop_px,crop_revision,
             best_ts,recorded_at,media_seconds,embedding_status,embedding,model_id)
        VALUES (%s,7,'7.jpg',100,1,%s,%s,10,'succeeded',%s::halfvec,%s)
    """, (run, source_start + timedelta(seconds=10), source_start + timedelta(seconds=10),
          HalfVector(vector() if scope_vector is None else scope_vector).to_text(), DEFAULT_MODEL))
    for at in clip_times:
        timestamp = source_start + timedelta(seconds=at)
        clip = conn.execute("""
            INSERT INTO clip(run_id,indexed_at,recorded_at,media_start,media_end)
            VALUES (%s,%s,%s,%s,%s) RETURNING id
        """, (run, timestamp, timestamp, at, at + 2)).fetchone()
        conn.execute("INSERT INTO clip_track VALUES (%s,%s,7)", (run, clip["id"]))
    return recording, run


def test_A3_stale_crop_result_cannot_publish(database, tmp_path):
    from threading import Event

    from src.appearance_mini.demo import DEMO_FILE
    from src.appearance_mini.pipeline import Capture, Crop
    from src.appearance_mini.worker import Worker

    root = tmp_path.resolve()
    first = Crop(7, "person", 100, 1, "first.jpg", 8, ANCHOR)
    in_flight = Crop(7, "person", 110, 2, "second.jpg", 9, ANCHOR)
    replacement = Crop(7, "person", 120, 3, "third.jpg", 10, ANCHOR)
    for crop in (first, in_flight, replacement):
        Image.new("RGB", (8, 8), "red").save(root / crop.path)
    first_waiting, first_release = Event(), Event()
    next_waiting, next_release = Event(), Event()

    class CapturedCrops:
        @staticmethod
        def require_available():
            pass

        @staticmethod
        def capture(_source, run, _duration, _stop, _progress, *, on_crops):
            on_crops([first])
            on_crops([in_flight])
            on_crops([first])  # An out-of-order retry cannot move the revision back.
            with database.connect() as conn:
                row = conn.execute("SELECT crop_path,crop_revision FROM track_appearance WHERE run_id=%s", (run,)).fetchone()
                assert row == {"crop_path": in_flight.path, "crop_revision": 2}
            return Capture({7: in_flight}, {8: {7}, 10: {7}}, {8: ANCHOR, 10: ANCHOR}, 0, 12)

    class BlockingModel(TestEncoder):
        @staticmethod
        def embed_crops(paths):
            if paths == [root / in_flight.path]:
                first_waiting.set()
                assert first_release.wait(10)
                return [vector()]
            assert paths == [root / replacement.path]
            next_waiting.set()
            assert next_release.wait(10)
            return [vector(0.0, 1.0)]

    pipeline = CapturedCrops()
    pipeline.root = root
    model = BlockingModel()
    library = Library(database, root, pipeline, model, window=2, upload_limit=5 * 1024**2)
    worker = Worker(database, library, None)
    with DEMO_FILE.open("rb") as file:
        recording = library.stage(file, "A.mp4", "A", "2026-05-02T09:00:00", "UTC")
    run = library.start(recording["id"], "detector")["run_id"]
    with database.connect() as conn:
        seed(conn, "B")  # Keep indexed search available while A has no ready crops.
    indexed = IndexedSearch(database, model, 86400, 1_000_000)
    query = IndexedQuery(attributes=["blue"], camera_key="A")
    worker.start()
    try:
        assert first_waiting.wait(10), "The worker did not begin embedding revision 2."
        crop_row = lambda conn: conn.execute(
            "SELECT * FROM track_appearance WHERE run_id=%s AND track_key=7", (run,)).fetchone()
        with database.connect() as conn:
            library.stage_crops(conn, recording, run, [replacement])
            library.stage_crops(conn, recording, run, [in_flight, replacement])
            row = crop_row(conn)
            assert (row["crop_revision"], row["crop_path"], row["embedding_status"]) == (3, replacement.path, "pending")
            assert row["embedding"] is row["model_id"] is row["embedding_error"] is None
        assert indexed.results(query)["hits"] == []
        first_release.set()
        assert next_waiting.wait(10), "The worker did not read the replacement revision."
        assert indexed.results(query)["hits"] == []
        next_release.set()
        _wait_until(lambda: library.status()["runs"],
                    lambda runs: any(row["run_id"] == run and row["state"] == "completed" for row in runs))
        hit, = indexed.results(query)["hits"]
        assert (hit["track_key"], hit["media_start"], hit["media_seconds"]) == (7, 10, 10)
        assert hit["score"] == pytest.approx(1)
        assert indexed.crop(hit["id"], 7) == replacement.path
    finally:
        first_release.set()
        next_release.set()
        worker.close()


def test_interrupted_index_discards_unpublished_crops_before_redecoding(database, tmp_path):
    from src.appearance_mini.demo import DEMO_FILE
    from src.appearance_mini.pipeline import Capture, Crop
    from src.appearance_mini.worker import Worker

    root = tmp_path.resolve()
    draft = Crop(7, "person", 120, 4, "discard.jpg", 8, ANCHOR)
    current = Crop(7, "person", 100, 1, "fresh.jpg", 8, ANCHOR)
    for crop in (draft, current):
        Image.new("RGB", (8, 8), "red").save(root / crop.path)

    class FreshCapture:
        @staticmethod
        def require_available():
            pass

        @staticmethod
        def capture(_source, _run, _duration, _stop, _progress, *, on_crops):
            on_crops([current])
            return Capture({7: current}, {8: {7}}, {8: ANCHOR}, 0, 10)

    pipeline = FreshCapture()
    pipeline.root = root
    model = TestEncoder()
    model.embed_crops = lambda paths: [vector() for _ in paths]
    library = Library(database, root, pipeline, model, window=2, upload_limit=5 * 1024**2)
    worker = Worker(database, library, None)
    with DEMO_FILE.open("rb") as file:
        recording = library.stage(file, "A.mp4", "A", None, None)
    run = library.start(recording["id"], "detector")["run_id"]
    with database.connect() as conn:
        conn.execute("UPDATE import_job SET state='indexing' WHERE run_id=%s", (run,))
        library.stage_crops(conn, recording, run, [draft])

    worker.start()
    try:
        status = lambda: library.status()["runs"][0]
        assert status()["state"] == "interrupted"
        library.resume(run)
        worker.wake()
        _wait_until(status, lambda row: row["state"] == "completed")
        with database.connect() as conn:
            crop = conn.execute("SELECT crop_path,crop_revision FROM track_appearance WHERE run_id=%s", (run,)).fetchone()
        assert crop == {"crop_path": current.path, "crop_revision": 1}
        assert (root / current.path).is_file()
        assert not (root / draft.path).exists()
    finally:
        worker.close()


def test_A12_scoped_representative_clip_and_map(database):
    with database.connect() as conn:
        seed(conn, "A", scope_vector=vector(0.8, 0.6))
        seed(conn, "B", clip_times=(10,))
    search = IndexedSearch(database, TestEncoder(), 86400, 1_000_000)
    base = IndexedQuery(attributes=["red"], camera_key="A")
    hits = search.results(base)["hits"]
    assert len(hits) == 1
    assert (hits[0]["camera_key"], hits[0]["media_start"]) == ("A", 11)
    assert hits[0]["score"] == pytest.approx(0.8, abs=0.001)
    narrowed = base.model_copy(update={"until": ANCHOR + timedelta(seconds=9)})
    assert search.results(narrowed)["hits"][0]["media_start"] == 8
    projection = search.projection(base)
    assert len(projection["points"]) == 1 and projection["points"][0]["track_key"] == 7


def test_A8_and_A9_reference_reuse_and_expiration(database):
    with database.connect() as conn:
        seed(conn, "A")
    model = TestEncoder()
    search = IndexedSearch(database, model, 86400, 1_000_000)
    buffer = BytesIO()
    Image.new("RGB", (24, 32), "red").save(buffer, format="PNG")
    ref = search.appearance_images.save(buffer.getvalue())
    assert search.appearance_images.save(buffer.getvalue()) == ref
    assert model.image_calls == 1
    with database.connect() as conn:
        conn.execute("UPDATE appearance_queries SET expires_at=now()+interval '1 minute'")
    search.results(IndexedQuery(appearance_image_id=ref["id"], camera_key="absent"))
    with database.connect() as conn:
        renewed = conn.execute("SELECT expires_at FROM appearance_queries").fetchone()["expires_at"]
        assert renewed > datetime.now(UTC) + timedelta(hours=23)
        conn.execute("UPDATE appearance_queries SET expires_at=now()-interval '1 second'")
    with pytest.raises(NotFound, match="Upload the image again"):
        search.results(IndexedQuery(appearance_image_id=ref["id"]))


def test_A16_and_A21_reuse_vectors_without_cuda_and_refuse_local_gap(database):
    with database.connect() as conn:
        recording, _ = seed(conn, "A")
        conn.execute("""
            INSERT INTO recording_search_coverage(id,recording_id,start_utc,end_utc,
                appearance_signature,appearance_count) VALUES (%s,%s,%s,%s,'detector',1)
        """, (uuid4(), recording, ANCHOR, ANCHOR + timedelta(seconds=60)))
    demand = OnDemand(database, library=None, query_model=TestEncoder(), default_minimum=None)
    fixture = dict(submission_id="test", channel_id="A", start_utc=ANCHOR,
                   end_utc=ANCHOR + timedelta(seconds=60), query="blue")
    request = SearchJobRequest(**fixture)
    job = demand.start(request, "detector")
    assert demand.start(request, "detector") == job
    with pytest.raises(SearchError, match="different search"):
        demand.start(SearchJobRequest(**(fixture | {"query": "red"})), "detector")
    with database.connect() as conn:
        row = conn.execute("SELECT * FROM on_demand_jobs WHERE id=%s", (job,)).fetchone()
    from threading import Event

    demand.process(row, Event())
    result = demand.snapshot(job, "all")
    assert result["state"] == "completed" and result["progress"]["done"] == 1
    assert result["results"][0]["score"] == pytest.approx(0)
    unsupported = SearchJobRequest(**(fixture | {"submission_id": "gap",
                                                  "end_utc": ANCHOR + timedelta(seconds=61)}))
    with pytest.raises(SearchError, match="No local recording covers"):
        demand.start(unsupported, "detector")
    with database.connect() as conn:
        assert conn.execute("SELECT count(*) FROM on_demand_jobs").fetchone()["count"] == 1


def test_labelled_footage_real_model_after_capture(database, tmp_path, capsys):
    """Keep capture controlled, then run the real worker, store, API and playback."""
    import av
    from fastapi.testclient import TestClient
    import json
    from pathlib import Path
    import time

    from src.appearance_mini.api import create_app
    from src.appearance_mini.pipeline import Capture, Crop, Model
    from src.appearance_mini.worker import Worker
    from src.core.appearance import AppearanceEmbedder

    fixture = os.environ.get("APPEARANCE_MINI_MODEL_FOOTAGE")
    if not fixture:
        pytest.skip("Provide the local Big Buck Bunny demo MP4 for the real-model crop fixture.")
    media, crops = tmp_path / "recordings", tmp_path / "crops"
    media.mkdir()
    crops.mkdir()
    labels = [
        ("rabbit", 1.5, (88, 13, 184, 171)), ("rabbit", 10.5, (18, 0, 280, 179)),
        ("daisies", 13.5, (0, 54, 173, 179)), ("butterfly", 25.5, (77, 4, 193, 105)),
    ]

    class LabelledCapture:
        root = crops

        @staticmethod
        def require_available():
            pass

        def capture(self, source, _run_id, duration, _stop, progress, *, on_crops):
            selected, windows, stamps = {}, {}, {}
            with av.open(str(source)) as video:
                stream = video.streams.video[0]
                assert (stream.width, stream.height) == (320, 180)
                origin = float((stream.start_time or 0) * stream.time_base)
                remaining = iter(enumerate(labels, start=1))
                target = next(remaining, None)
                for frame in video.decode(stream):
                    if target is None:
                        break
                    key, (label, desired, box) = target
                    position = float(frame.pts * frame.time_base) - origin
                    if position < desired:
                        continue
                    jpg = f"fixture-{key}.jpg"
                    frame.to_image().crop(box).convert("RGB").save(self.root / jpg, quality=92)
                    stamp = datetime.now(UTC)
                    selected[key] = Crop(key, label, box[3] - box[1], 1, jpg, position, stamp)
                    on_crops([selected[key]])
                    window = float(int(position))
                    windows[window], stamps[window] = {key}, stamp
                    progress(position)
                    target = next(remaining, None)
            assert len(selected) == len(labels)
            return Capture(selected, windows, stamps, 0, duration)

    model = Model("cpu")
    library = Library(database, media, LabelledCapture(), model, window=2, upload_limit=20 * 1024**2)
    indexed = IndexedSearch(database, model, 86400, 1_000_000)
    demand = OnDemand(database, library, model, None)
    worker = Worker(database, library, demand)
    app = create_app(database, library, indexed, demand, worker, "labelled-capture", tmp_path / "playback")

    def wait_for(load):
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            snap = load()
            if snap["state"] in {"completed", "failed", "interrupted", "stopped"}:
                assert snap["state"] == "completed", snap.get("error")
                return snap
            time.sleep(0.1)
        pytest.fail("Appearance worker failed to finish the local fixture.")

    worker.start()
    try:
        client = TestClient(app)
        with Path(fixture).open("rb") as footage:
            response = client.post("/uploads?staged=true",
                                   files={"file": ("known-footage.mp4", footage, "video/mp4")},
                                   data={"camera_key": "Fixture", "recorded_start": "2026-05-02T09:00:00",
                                         "recording_timezone": "UTC"})
        assert response.status_code == 201, response.text
        recording = response.json()
        response = client.post("/ingestion/runs", json={"inputs": [{"upload_id": recording["id"]}]})
        assert response.status_code == 202, response.text
        run = response.json()["run_id"]
        wait_for(lambda: next(job for job in client.get("/ingestion").json()["runs"] if job["run_id"] == run))
        assert client.get("/capabilities").json()["attributes"]
        body = {"attributes": ["a large white rabbit"], "recording_id": recording["id"], "exact": True}
        response = client.post("/search", json=body)
        assert response.status_code == 200, response.text
        text_hit = response.json()["hits"][0]
        assert text_hit["object_class"] == "rabbit"
        clip_id, track_key = text_hit["id"], text_hit["track_key"]
        jpeg = client.get(f"/clips/{clip_id}/tracks/{track_key}/crop")
        assert jpeg.status_code == 200
        uploaded = client.post("/search/appearance-images", files={"image": ("crop.jpg", jpeg.content, "image/jpeg")})
        assert uploaded.status_code == 200, uploaded.text
        photo_hit = client.post("/search", json={"appearance_image_id": uploaded.json()["id"],
                                               "recording_id": recording["id"]}).json()["hits"][0]
        assert photo_hit["track_key"] == track_key and photo_hit["score"] > 0.99
        playback = client.get(f"/clips/{clip_id}/recording")
        assert playback.status_code == 200 and float(playback.headers["x-media-start"]) > 0
        response = client.post("/search/jobs", json={"submission_id": "fixture-rerank", "channel_id": "Fixture",
                                                    "start_utc": "2026-05-02T09:00:00Z", "end_utc": "2026-05-02T09:00:36Z",
                                                    "query": "white daisy flowers"})
        assert response.status_code == 202, response.text
        job = response.json()["id"]
        rerank = wait_for(lambda: client.get(f"/search/jobs/{job}").json())
        assert rerank["results"][0]["object_class"] == "daisies"
        item = rerank["results"][0]
        response = client.get(f"/search/jobs/{job}/observations/{item['id']}/video")
        assert response.status_code == 200 and float(response.headers["x-media-start"]) > 0
        with capsys.disabled():
            print(json.dumps({"checkpoint": AppearanceEmbedder._DEFAULT_REVISION,
                              "capture": "labeled crops from local MP4, supplied by the fixture",
                              "text_rank": 1, "text_score": text_hit["score"],
                              "photo_rank": 1, "photo_score": photo_hit["score"],
                              "source_offset": float(playback.headers["x-media-start"]),
                              "on_demand_reused_rank": 1, "on_demand_score": item["score"],
                              "on_demand_source_offset": float(response.headers["x-media-start"])}))
    finally:
        worker.close()


def _wait_until(fetch, needed, *, timeout=8):
    import time

    expires = time.monotonic() + timeout
    while time.monotonic() < expires:
        last = fetch()
        if needed(last):
            return last
        time.sleep(0.05)
    pytest.fail(f"Expected worker state was not reached: {last!r}")


def test_A2_recovers_pending_work_then_retries_without_decoding(database, tmp_path):
    from src.appearance_mini.worker import Worker

    class SavedCrops:
        root = tmp_path.resolve()

        @staticmethod
        def require_available():
            pass

        @staticmethod
        def capture(*_args, **_kwargs):
            pytest.fail("A completed indexing receipt must prevent re-decoding.")

    model = TestEncoder()
    model.embed_crops = lambda paths: [vector() for _ in paths]
    with database.connect() as conn:
        recording, run = seed(conn, "A")
        conn.execute("UPDATE import_job SET state='appearance' WHERE run_id=%s", (run,))
        conn.execute("""
            UPDATE track_appearance SET embedding=NULL,model_id=NULL,embedding_status='pending' WHERE run_id=%s
        """, (run,))

    library = Library(database, tmp_path, SavedCrops(), model, window=2, upload_limit=1024)
    worker = Worker(database, library, None)
    worker.start()
    try:
        current = lambda: library.status()["runs"][0]
        failed = _wait_until(current, lambda row: row["state"] == "failed")
        assert failed["failed"] == 1 and failed["ready"] == 0
        assert failed["index_finished_at"]
        Image.new("RGB", (8, 8), "red").save(tmp_path / "7.jpg")
        assert library.retry(recording) == 1
        worker.wake()
        repaired = _wait_until(current, lambda row: row["ready"] == 1 and not row["retry_crops"])
        assert repaired["state"] == "failed"
        library.resume(run)
        worker.wake()
        _wait_until(current, lambda row: row["state"] == "completed")
    finally:
        worker.close()


def test_A17_cancel_uncovered_part_retains_ready_observation(database, tmp_path):
    from threading import Event

    from src.appearance_mini.pipeline import check_stop
    from src.appearance_mini.worker import Worker

    entered = Event()

    class BlockingCapture:
        root = tmp_path.resolve()

        @staticmethod
        def require_available():
            pass

        @staticmethod
        def capture(_source, _run, _duration, stop, _progress, **_kwargs):
            entered.set()
            assert stop.wait(5), "The job was not cancelled."
            check_stop(stop)

    with database.connect() as conn:
        first, _ = seed(conn, "A")
        conn.execute("""
            INSERT INTO recording_search_coverage(id,recording_id,start_utc,end_utc,appearance_signature,appearance_count)
            VALUES (%s,%s,%s,%s,'fixture',1)
        """, (uuid4(), first, ANCHOR, ANCHOR + timedelta(seconds=60)))
        conn.execute("""
            INSERT INTO recording(id,camera_key,name,media_path,duration_seconds,recorded_start,recording_timezone)
            VALUES (%s,'A','second.mp4','second.mp4',60,%s,'UTC')
        """, (uuid4(), ANCHOR + timedelta(seconds=60)))
    model = TestEncoder()
    library = Library(database, tmp_path.resolve(), BlockingCapture(), model, window=2, upload_limit=1024)
    demand = OnDemand(database, library, model, None)
    worker = Worker(database, library, demand)
    worker.start()
    try:
        request = SearchJobRequest(submission_id="stop-fixture", channel_id="A", query="red",
                                   start_utc=ANCHOR, end_utc=ANCHOR + timedelta(seconds=120))
        job_id = demand.start(request, "fixture")
        worker.wake()
        assert entered.wait(5), "Processing never entered the uncovered interval."
        running = demand.snapshot(job_id, None)
        assert len(running["results"]) == 1 and running["results"][0]["recording_id"] == first
        demand.stop(job_id)
        worker.cancel(job_id)
        stopped = _wait_until(lambda: demand.snapshot(job_id, None), lambda state: state["state"] == "stopped")
        assert stopped["results"] == running["results"]
    finally:
        worker.close()


def test_on_demand_supersedes_pending_crop_while_embedding(database, tmp_path):
    from threading import Event

    from src.appearance_mini.pipeline import Capture, Crop
    from src.appearance_mini.worker import Worker

    root = tmp_path.resolve()
    first = Crop(7, "person", 100, 1, "first.jpg", 8, ANCHOR)
    in_flight = Crop(7, "person", 110, 2, "second.jpg", 9, ANCHOR)
    replacement = Crop(7, "person", 120, 3, "third.jpg", 10, ANCHOR)
    for crop in (first, in_flight, replacement):
        Image.new("RGB", (8, 8), "blue").save(root / crop.path)
    first_waiting, first_release = Event(), Event()
    next_waiting, next_release = Event(), Event()
    capture_run = None

    class CapturedCrops:
        @staticmethod
        def require_available():
            pass

        @staticmethod
        def capture(_source, run, _duration, _stop, _progress, *, interval, on_crops):
            nonlocal capture_run
            capture_run = run
            on_crops([first])
            on_crops([in_flight])
            on_crops([first])
            return Capture({7: in_flight}, {}, {}, *interval)

    class BlockingModel(TestEncoder):
        @staticmethod
        def embed_crops(paths):
            if paths == [root / in_flight.path]:
                first_waiting.set()
                assert first_release.wait(10)
                return [vector()]
            assert paths == [root / replacement.path]
            next_waiting.set()
            assert next_release.wait(10)
            return [vector(0.0, 1.0)]

    with database.connect() as conn:
        seed(conn, "A")
    pipeline = CapturedCrops()
    pipeline.root = root
    model = BlockingModel()
    library = Library(database, root, pipeline, model, window=2, upload_limit=1024)
    demand = OnDemand(database, library, model, None)
    worker = Worker(database, library, demand)
    request = SearchJobRequest(submission_id="crop-versions", channel_id="A", start_utc=ANCHOR,
                               end_utc=ANCHOR + timedelta(seconds=12), query="blue")
    job_id = demand.start(request, "detector")
    worker.start()
    try:
        assert first_waiting.wait(10), "The worker did not begin embedding revision 2."
        with database.connect() as conn:
            job = conn.execute("SELECT * FROM on_demand_jobs WHERE id=%s", (job_id,)).fetchone()
            part, = demand._plan(conn, job)
            demand.stage_crops(conn, job, part, capture_run, [replacement, in_flight, replacement])
            rows = conn.execute("""
                SELECT version,state,embedding,score FROM on_demand_observations WHERE job_id=%s ORDER BY version
            """, (job_id,)).fetchall()
            assert [(row["version"], row["state"]) for row in rows] == [(1, "cancelled"), (2, "cancelled"), (3, "pending")]
            assert all(row["embedding"] is row["score"] is None for row in rows)
        first_release.set()
        assert next_waiting.wait(10), "The worker did not embed the replacement."
        draining = demand.snapshot(job_id, None)
        assert draining["state"] == "draining" and draining["results"] == []
        next_release.set()
        finished = _wait_until(lambda: demand.snapshot(job_id, None), lambda state: state["state"] == "completed")
        hit, = finished["results"]
        assert (hit["track_key"], hit["media_seconds"], hit["score"]) == (7, 10, 1)
        assert finished["counts"] == {"ready": 1, "cancelled": 2}
        with database.connect() as conn:
            evidence = conn.execute("""
                SELECT version,crop_path FROM on_demand_observations WHERE id=%s
            """, (hit["id"],)).fetchone()
            assert evidence == {"version": 3, "crop_path": replacement.path}
            assert conn.execute("""
                SELECT appearance_count FROM recording_search_coverage WHERE appearance_job_id=%s
            """, (job_id,)).fetchone()["appearance_count"] == 1
    finally:
        first_release.set()
        next_release.set()
        worker.close()


def test_A19_stop_after_index_keeps_ready_crops_and_resumes(database, tmp_path):
    from threading import Event

    from src.appearance_mini.worker import Worker

    inference_started = Event()
    release = Event()

    class SavedCrops:
        root = tmp_path.resolve()

        @staticmethod
        def require_available():
            pass

        @staticmethod
        def capture(*_args, **_kwargs):
            pytest.fail("An indexed recording must not be decoded again on resume.")

    class BlockingModel(TestEncoder):
        @staticmethod
        def embed_crops(paths):
            inference_started.set()
            assert release.wait(5)
            return [vector() for _ in paths]

    with database.connect() as conn:
        _, run = seed(conn, "A")
        conn.execute("UPDATE import_job SET state='appearance' WHERE run_id=%s", (run,))
        conn.execute("INSERT INTO track VALUES (%s,8,'person')", (run,))
        conn.execute("""
            INSERT INTO track_appearance(run_id,track_key,crop_path,crop_px,crop_revision,best_ts,media_seconds)
            VALUES (%s,8,'pending.jpg',80,1,now(),11)
        """, (run,))
    Image.new("RGB", (8, 8), "blue").save(tmp_path / "pending.jpg")
    library = Library(database, tmp_path.resolve(), SavedCrops(), BlockingModel(), window=2, upload_limit=1024)
    worker = Worker(database, library, None)
    worker.start()
    try:
        assert inference_started.wait(5)
        library.stop(run)
        worker.cancel(run)
        release.set()
        current = lambda: library.status()["runs"][0]
        stopped = _wait_until(current, lambda row: row["state"] == "stopped")
        assert stopped["ready"] == 1 and stopped["pending"] == 1
        assert stopped["index_finished_at"] is not None
        library.resume(run)
        worker.wake()
        complete = _wait_until(current, lambda row: row["state"] == "completed")
        assert complete["ready"] == 2 and complete["pending"] == 0
        assert complete["index_finished_at"] == stopped["index_finished_at"]
    finally:
        release.set()
        worker.close()


def test_batch_admission_is_atomic_and_worker_processes_one_file_at_a_time(database, tmp_path):
    from threading import Event

    from fastapi.testclient import TestClient

    from src.appearance_mini.api import create_app
    from src.appearance_mini.pipeline import Capture
    from src.appearance_mini.worker import Worker

    first_started = Event()
    allow_first_to_finish = Event()
    calls = []
    media = tmp_path.resolve()

    class ControlledCapture:
        root = media

        @staticmethod
        def require_available():
            pass

        @staticmethod
        def capture(source, _run, duration, _stop, _progress, *, on_crops):
            calls.append(source.name)
            if source.name == "first.mp4":
                first_started.set()
                assert allow_first_to_finish.wait(10)
                raise SearchError("First recording failed.")
            return Capture({}, {}, {}, 0, duration)

    ids = sorted((uuid4(), uuid4()), reverse=True)
    with database.connect() as conn:
        for recording_id, filename in zip(ids, ("first.mp4", "second.mp4"), strict=True):
            conn.execute("""
                INSERT INTO recording(id,camera_key,name,media_path,duration_seconds)
                VALUES (%s,'A',%s,%s,10)
            """, (recording_id, filename, filename))

    model = TestEncoder()
    library = Library(database, media, ControlledCapture(), model, window=2, upload_limit=1024)
    indexed = IndexedSearch(database, model, 86400, 1_000_000)
    worker = Worker(database, library, None)
    app = create_app(database, library, indexed, None, worker, "batch-fixture", media / "playback")

    # The database fixture already initialized and locked the schema.
    client = TestClient(app)
    worker.start()
    try:
        def queue(*recording_ids):
            return client.post("/ingestion/runs", json={
                "inputs": [{"upload_id": str(recording_id)} for recording_id in recording_ids],
            })

        assert queue(ids[0], uuid4()).status_code == 404
        assert client.get("/ingestion").json()["runs"] == []

        response = queue(*ids)
        assert response.status_code == 202
        runs = response.json()["runs"]
        assert [row["recording_id"] for row in runs] == [str(recording_id) for recording_id in ids]
        assert first_started.wait(10)
        states = {row["name"]: row["state"] for row in client.get("/ingestion").json()["runs"]}
        assert states == {"first.mp4": "indexing", "second.mp4": "queued"}
        assert calls == ["first.mp4"]

        repeated = queue(*ids, ids[0])
        assert [row["run_id"] for row in repeated.json()["runs"]] == [row["run_id"] for row in runs]
        assert queue(ids[0]).json()["run_id"] == runs[0]["run_id"]

        allow_first_to_finish.set()
        results = _wait_until(lambda: client.get("/ingestion").json()["runs"], lambda rows: all(
            row["state"] in {"failed", "completed"} for row in rows
        ))
        assert {row["name"]: row["state"] for row in results} == {"first.mp4": "failed", "second.mp4": "completed"}
        assert calls == ["first.mp4", "second.mp4"]
    finally:
        allow_first_to_finish.set()
        worker.close()
        client.close()
