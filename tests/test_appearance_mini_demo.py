from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.appearance_mini.api import create_app
from src.appearance_mini.demo import DEMO_FILE, DEMO_LABELS, DEMO_WINDOW, DemoCapture
from src.appearance_mini.library import Library
from src.appearance_mini.on_demand import OnDemand
from src.appearance_mini.search import IndexedSearch
from src.appearance_mini.worker import Worker
from src.core.errors import IngestionCancelled, SearchError

from tests.test_appearance_mini_database import TestEncoder, database


def test_demo_capture_only_accepts_the_bundled_recording(tmp_path):
    root = tmp_path.resolve()
    pipeline = DemoCapture(root)
    bad = root / DEMO_FILE.name
    bad.write_bytes(b"not the bundled video")
    with pytest.raises(SearchError, match="original bundled"):
        pipeline.capture(bad, uuid4(), 36.0, Event(), lambda _: None)

    stages = []
    captured = pipeline.capture(DEMO_FILE, uuid4(), 36.0, Event(), stages.append)
    assert captured.end == 36.0 and stages[-1] == 36.0
    assert [crop.label for crop in captured.crops.values()] == [label for label, _, _ in DEMO_LABELS]
    assert [crop.at for crop in captured.crops.values()] == [at for _, at, _ in DEMO_LABELS]
    assert list(captured.windows) == [1.0, 10.0, 13.0, 25.0]
    assert all((root / crop.path).is_file() for crop in captured.crops.values())

    partial = pipeline.capture(DEMO_FILE, uuid4(), 36.0, Event(), lambda _: None, interval=(11.0, 20.0))
    assert [(crop.label, crop.at) for crop in partial.crops.values()] == [("daisies", 13.5)]
    assert (partial.start, partial.end, partial.windows) == (11.0, 20.0, {})

    stopped = Event()
    stopped.set()
    with pytest.raises(IngestionCancelled):
        pipeline.capture(DEMO_FILE, uuid4(), 36.0, stopped, lambda _: None)


def test_demo_loading_is_idempotent_and_uploads_are_disabled(database, tmp_path):
    root = tmp_path.resolve()
    media, crops = root / "recordings", root / "crops"
    media.mkdir()
    crops.mkdir()
    demo = DemoCapture(crops)
    model = TestEncoder()
    library = Library(database, media, demo, model, window=DEMO_WINDOW, upload_limit=20 * 1024**2)
    indexed = IndexedSearch(database, model, 86400, 1_000_000)
    demand = OnDemand(database, library, model, None)
    worker = Worker(database, library, demand)
    normal = TestClient(create_app(database, library, indexed, demand, worker, "normal", root / "playback"))
    assert normal.post("/demo/load").status_code == 404
    assert normal.get("/capabilities").json() == {"attributes": False}

    app = create_app(database, library, indexed, demand, worker, "demo-signature", root / "playback", demo=demo)
    client = TestClient(app)
    assert client.get("/capabilities").json()["demo"]["labeled_crops"] == 4
    first = client.post("/demo/load")
    second = client.post("/demo/load")
    assert first.status_code == second.status_code == 202
    assert first.json()["recording"]["id"] == second.json()["recording"]["id"]
    assert first.json()["run"]["run_id"] == second.json()["run"]["run_id"]
    assert len(list(media.glob("*.mp4"))) == 1
    rejected = client.post("/uploads", files={"file": ("other.mp4", b"other", "video/mp4")})
    assert rejected.status_code == 400
    assert "bundled recording" in rejected.json()["detail"]
    assert len(client.get("/ingestion").json()["recordings"]) == 1


def test_concurrent_preview_publish_ignores_in_progress_files(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    from src.core.playback import PlaybackService

    root = tmp_path.resolve()
    renderer = PlaybackService(root)
    transient = root / "other-request-temp.mp4"
    transient.write_bytes(b"in progress")
    original_stat = Path.stat

    def volatile_stat(path, *args, **kwargs):
        if path == transient:
            raise FileNotFoundError("Simulate an in-progress file being renamed")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", volatile_stat)
    with ThreadPoolExecutor(max_workers=2) as threads:
        jobs = [threads.submit(renderer.get, DEMO_FILE, 13.5, 8.0) for _ in range(2)]
        first, second = [job.result(timeout=20) for job in jobs]
    assert first == second and first.is_file() and first.stat().st_size > 0
