from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import torch

from src.appearance_mini.api import SearchJobRequest
from src.appearance_mini.on_demand import plan_parts, score_cutoff
from src.appearance_mini.pipeline import safe_path
from src.appearance_mini.search import IndexedQuery, scope
from src.core.detect import _keep_best_crops
from src.core.errors import SearchError


def test_A1_rounded_height_keeps_first_tie_and_ignores_too_small_clipped_crop():
    track = SimpleNamespace(track_id=7, best_px=0, best_crop=None, best_pts=None)
    frame = torch.zeros((3, 200, 200), dtype=torch.uint8)
    for at, box in (
        (8, (0.1, 0.1, 0.4, 0.55)),
        (10, (0.1, 0.1, 0.425, 0.6)),
        (12, (0.1, 0.1, 0.45, 0.6)),
        (13, (-0.2, 0.1, 0.016, 0.7)),
    ):
        det = SimpleNamespace(track_id=7, bbox=box)
        _keep_best_crops([track], [det], SimpleNamespace(full=frame, pts=at))
    assert track.best_pts == 10
    assert track.best_px == 100
    det = SimpleNamespace(track_id=7, bbox=(0.1, -0.175, 0.45, 0.45))
    _keep_best_crops([track], [det], SimpleNamespace(full=frame, pts=14))
    assert track.best_pts == 14
    assert track.best_crop.shape == (3, 90, 70)
    assert track.best_px == 125


def test_A4_exclusive_search_and_scoped_clock_validation():
    with pytest.raises(ValueError, match="one reference photo"):
        IndexedQuery(attributes=["red backpack"], appearance_image_id=uuid4())
    query = IndexedQuery(attributes=["red backpack", "black shoes"], camera_key="A",
                         clock="capture", since="2026-04-03T10:30:00")
    assert query.attributes == ["red backpack", "black shoes"]
    sql, parameters = scope(query)
    assert sql == "r.camera_key=%s AND c.legacy_capture_at >= %s"
    assert parameters == ["A", datetime(2026, 4, 3, 10, 30)]
    with pytest.raises(ValueError, match="selected clock"):
        IndexedQuery(attributes=["red backpack"], since="2026-04-03T10:30:00")


@pytest.mark.parametrize("seconds,characters,accepted", [
    (31 * 86400, 512, True), (31 * 86400 + 1, 512, False),
    (0, 12, False), (5, 513, False),
])
def test_A15_interval_and_description_limits(seconds, characters, accepted):
    start = datetime(2026, 4, 3, tzinfo=UTC)
    values = dict(submission_id="id", channel_id="A", start_utc=start,
                  end_utc=start + timedelta(seconds=seconds), query="x" * characters)
    if accepted:
        assert SearchJobRequest(**values).end_utc == values["end_utc"]
    else:
        with pytest.raises(ValueError):
            SearchJobRequest(**values)


def test_A16_and_A21_plan_only_uncovered_parts_or_report_unavailable_media():
    start = datetime(2026, 4, 3, 9, tzinfo=UTC)
    halfway, end = start + timedelta(minutes=5), start + timedelta(minutes=10)
    first = dict(id=uuid4(), recorded_start=start, duration_seconds=300)
    second = dict(id=uuid4(), recorded_start=halfway, duration_seconds=300)
    donor = uuid4()
    coverage = [dict(recording_id=first["id"], start_utc=start, end_utc=halfway, appearance_job_id=donor)]
    parts = plan_parts(start, end, [first, second], coverage)
    assert [(p.start, p.end, p.covered, p.donor) for p in parts] == [
        (start, halfway, True, donor), (halfway, end, False, None),
    ]
    with pytest.raises(SearchError, match="09:05:00.*09:10:00"):
        plan_parts(start, end, [first], coverage)


def test_A20_inclusive_similarity_bound_and_saved_default():
    assert score_cutoff("0.80", 0.5) == 0.8
    assert score_cutoff("all", 0.5) is None
    assert score_cutoff("default", 0.5) == 0.5
    for raw in ("nan", "-1.001", "1.01"):
        with pytest.raises(SearchError, match="between -1 and 1"):
            score_cutoff(raw, None)


def test_managed_path_resolves_a_canonical_root_and_rejects_external_items(tmp_path):
    root = tmp_path.resolve()
    assert safe_path(root, "nested/crop.jpg") == root / "nested/crop.jpg"
    (root / "outside").symlink_to(root.parent)
    for bad in ("../outside.jpg", "outside/other.jpg", str(root / "absolute.jpg")):
        with pytest.raises(ValueError, match="outside"):
            safe_path(root, bad)


def test_capture_stages_each_improved_crop_before_discarding_the_old_file(tmp_path, monkeypatch):
    import sys
    from threading import Event

    from src.appearance_mini.pipeline import CudaCapture
    from src.config import CvCfg

    boxes = iter([
        (0.20, 0.20, 0.70, 0.70), (0.20, 0.15, 0.70, 0.75), (0.21, 0.15, 0.70, 0.75),
    ])

    class Decoder:
        def __init__(self, _config, on_frame, *, stop_event):
            self.on_frame = on_frame
            self.failed = False
            self.frames_decoded = 3
            self.first_recorded_media = 0.0
            self.last_recorded_media = 1.0
            self.fps = 2

        def run(self):
            for at in (0.0, 0.5, 1.0):
                self.on_frame(at, torch.zeros((3, 100, 100), dtype=torch.uint8), at)

    monkeypatch.setitem(sys.modules, "src.decode", SimpleNamespace(StreamDecoder=Decoder))
    capture = CudaCapture(CvCfg(track_min_hits=1, detect_fps=2), tmp_path, window=2, stride=1)
    monkeypatch.setattr(capture, "require_available", lambda: None)
    capture.detector = SimpleNamespace(detect=lambda *_args: [("person", 0.9, next(boxes))])
    staged = []

    def on_crops(crops):
        for crop in crops:
            assert (tmp_path / crop.path).is_file()
            if staged:
                assert (tmp_path / staged[-1].path).is_file()
            staged.append(crop)

    result = capture.capture(tmp_path / "recording.mp4", uuid4(), 1.5, Event(), lambda _at: None,
                             on_crops=on_crops)
    assert [(crop.version, crop.pixel_height, crop.at) for crop in staged] == [(1, 50, 0), (2, 60, 0.5)]
    assert result.crops == {staged[1].key: staged[1]}
    assert not (tmp_path / staged[0].path).exists()
    assert (tmp_path / staged[1].path).is_file()
