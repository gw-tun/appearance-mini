"""Labeled demo footage for testing the real Appearance model without a detector."""
from datetime import UTC, datetime
import math
from pathlib import Path
import shutil
from threading import Lock
from uuid import uuid4

from ..core.errors import SearchError, Unavailable
from .pipeline import Capture, Crop, check_stop, safe_path

DEMO_FILE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "big-buck-bunny.mp4"
DEMO_HASH = "b101d002affe16158357474d0f108e9335f8056ce3e7ac85cce9e4c004399204"
DEMO_CAMERA = "Big Buck Bunny demo"
DEMO_START = "2026-05-02T09:00:00"
DEMO_QUERY = "a large white rabbit"
DEMO_ON_DEMAND_QUERY = "white daisy flowers"
DEMO_WINDOW = 2.0
DEMO_STRIDE = 1.0
DEMO_LABELS = (
    ("rabbit", 1.5, (88, 13, 184, 171)),
    ("rabbit", 10.5, (18, 0, 280, 179)),
    ("daisies", 13.5, (0, 54, 173, 179)),
    ("butterfly", 25.5, (77, 4, 193, 105)),
)


def verify_demo(source: Path):
    """Reject other recordings even if a file is renamed to the demo filename."""
    try:
        with source.open("rb") as stream:
            from hashlib import file_digest

            digest = file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise Unavailable("The bundled demo recording is missing.") from exc
    if digest != DEMO_HASH:
        raise SearchError("Demo mode requires the original bundled Big Buck Bunny MP4.")


class DemoCapture:
    def __init__(self, crops: Path):
        self.root = crops
        self._load_lock = Lock()

    @property
    def info(self):
        return {
            "title": "Big Buck Bunny",
            "camera_key": DEMO_CAMERA,
            "text_query": DEMO_QUERY,
            "on_demand_query": DEMO_ON_DEMAND_QUERY,
            "labeled_crops": len(DEMO_LABELS),
        }

    def require_available(self):
        verify_demo(DEMO_FILE)

    def load(self, library, signature):
        """Stage and queue the single bundled recording, including after reload."""
        with self._load_lock:
            self.require_available()
            with library.db.connect() as conn:
                recording = conn.execute("""
                    SELECT id,camera_key,name,duration_seconds,recorded_start,recording_timezone,media_path
                    FROM recording WHERE camera_key=%s AND name=%s
                    ORDER BY created_at LIMIT 1
                """, (DEMO_CAMERA, DEMO_FILE.name)).fetchone()
            if recording is None:
                with DEMO_FILE.open("rb") as source:
                    recording = library.stage(source, DEMO_FILE.name, DEMO_CAMERA, DEMO_START, "UTC")
            else:
                verify_demo(safe_path(library.media, recording.pop("media_path")))
            run = library.start(recording["id"], signature)
            return {"recording": recording, "run": run}

    def capture(self, source, run_id, duration, stop, progress, *, interval=None, on_crops=None):
        import av

        verify_demo(source)
        first, last = interval or (0.0, duration)
        if not 0 <= first < last <= duration:
            raise SearchError("Select an interval within the demo recording.")
        targets = [
            (key, label, at, box) for key, (label, at, box) in enumerate(DEMO_LABELS, start=1)
            if first <= at < last
        ]
        crops, windows, stamps = {}, {}, {}
        directory = self.root / str(run_id) / str(uuid4())
        directory.mkdir(parents=True)
        selected = 0
        try:
            if targets:
                with av.open(str(source)) as video:
                    stream = video.streams.video[0]
                    if (stream.width, stream.height) != (320, 180):
                        raise SearchError("The demo frame dimensions have changed.")
                    origin = float((stream.start_time or 0) * stream.time_base)
                    for frame in video.decode(stream):
                        check_stop(stop)
                        if frame.pts is None:
                            continue
                        position = float(frame.pts * frame.time_base) - origin
                        if position >= last:
                            break
                        key, label, at, box = targets[selected]
                        if position < at:
                            continue
                        path = directory / f"{key}-1.jpg"
                        frame.to_image().crop(box).convert("RGB").save(path, quality=92)
                        stamp = datetime.now(UTC)
                        crops[key] = Crop(key, label, box[3] - box[1], 1,
                                          path.relative_to(self.root).as_posix(), position, stamp)
                        if on_crops is not None:
                            on_crops([crops[key]])
                        if interval is None:
                            window = math.floor(position / DEMO_STRIDE) * DEMO_STRIDE
                            windows.setdefault(window, set()).add(key)
                            stamps[window] = stamp
                        progress(position)
                        selected += 1
                        if selected == len(targets):
                            break
                if selected != len(targets):
                    raise Unavailable("Could not decode all selected demo annotations.")
            check_stop(stop)
            progress(last)
            return Capture(crops, windows, stamps, first, last)
        except BaseException:
            shutil.rmtree(directory)
            raise
