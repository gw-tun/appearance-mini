"""Finite CUDA capture and the shared saved-crop encoder."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import math
from pathlib import Path
import threading
from types import SimpleNamespace
from uuid import UUID, uuid4

from PIL import Image

from ..config import CvCfg, StreamCfg
from ..core.appearance import AppearanceEmbedder
from ..core.appearance_references import checked_vector
from ..core.detect import _keep_best_crops, _resize
from ..core.detector import load_detector
from ..core.errors import IngestionCancelled, Unavailable
from ..core.tracking import ByteTrack, Detection

log = logging.getLogger(__name__)


def safe_path(root: Path, relative: str) -> Path:
    child = (root / relative).resolve()
    if Path(relative).is_absolute() or child == root or not child.is_relative_to(root):
        raise ValueError("Evidence path is outside the managed root.")
    return child


def check_stop(stop: threading.Event):
    if stop.is_set():
        raise IngestionCancelled("Processing was stopped.")


@dataclass(frozen=True)
class Crop:
    key: int
    label: str
    pixel_height: int
    version: int
    path: str
    at: float
    stamp: datetime


@dataclass(frozen=True)
class Capture:
    crops: dict[int, Crop]
    windows: dict[float, set[int]]
    indexed_times: dict[float, datetime]
    start: float
    end: float


class CudaCapture:
    def __init__(self, config: CvCfg, crops: Path, *, window: float, stride: float):
        self.config = config
        self.root = crops
        self.window = window
        self.stride = stride
        self.detector = None

    def require_available(self):
        import torch

        if not torch.cuda.is_available():
            raise Unavailable("Recording ingestion requires a CUDA host.")
        if not Path(self.config.model_path).is_file():
            raise Unavailable("The configured TorchScript detector is unavailable.")
        try:
            from ..decode import StreamDecoder  # noqa: F401
        except (ImportError, OSError, RuntimeError) as exc:
            raise Unavailable(f"The NVDEC runtime is unavailable: {exc}") from exc

    def capture(self, source: Path, run_id: UUID, duration: float, stop: threading.Event,
                progress, *, interval: tuple[float, float] | None = None,
                on_crops: Callable[[list[Crop]], None] | None = None) -> Capture:
        self.require_available()
        from ..decode import StreamDecoder

        if self.detector is None:
            self.detector = load_detector(self.config)
        directory = self.root / str(run_id) / str(uuid4())
        directory.mkdir(parents=True)
        tracker = ByteTrack(max_age=self.config.track_max_age, min_hits=self.config.track_min_hits,
                            iou_threshold=self.config.track_iou)
        selected: dict[int, Crop] = {}
        windows: dict[float, set[int]] = {}
        indexed_times: dict[float, datetime] = {}
        first, last = interval or (0.0, duration)
        next_detection = first
        next_progress = first

        def frame(pts, full, _media):
            nonlocal next_detection, next_progress
            if pts >= next_progress:
                progress(pts)
                next_progress = pts + 2
            if pts + 1e-6 < next_detection:
                return
            next_detection = pts + 1 / self.config.detect_fps
            resized, _scale = _resize(full, self.config.input_size)
            boxes = self.detector.detect(resized, self.config.classes, self.config.min_score)
            detections = tracker.update([Detection(cls=c, score=s, bbox=b) for c, s, b in boxes], pts)
            tracks = tracker.tracks()
            _keep_best_crops(tracks, detections, SimpleNamespace(full=full, pts=pts))
            changed, superseded = [], []
            for track in tracks:
                old = selected.get(track.track_id)
                if track.best_crop is None or (old and old.pixel_height >= track.best_px):
                    continue
                version = old.version + 1 if old else 1
                path = directory / f"{track.track_id}-{version}.jpg"
                Image.fromarray(track.best_crop.transpose(1, 2, 0)).save(path, format="JPEG", quality=92)
                crop = Crop(track.track_id, track.cls, track.best_px, version,
                            path.relative_to(self.root).as_posix(), track.best_pts, datetime.now(UTC))
                selected[track.track_id] = crop
                changed.append(crop)
                if old:
                    superseded.append(old.path)
            if changed and on_crops is not None:
                try:
                    on_crops(changed)
                except IngestionCancelled:
                    # A concurrent stop may reach the database before it
                    # reaches the decoder's cooperative stop event.
                    stop.set()
                    raise
            # The worker drains only after capture. These superseded files
            # were staged during this capture and were never published.
            for path in superseded:
                safe_path(self.root, path).unlink(missing_ok=True)
            if interval is None:
                keys = {det.track_id for det in detections if det.track_id}
                for index in range(max(0, math.floor((pts - self.window) / self.stride) + 1),
                                   math.floor(pts / self.stride) + 1):
                    at = index * self.stride
                    windows.setdefault(at, set()).update(keys)
                    indexed_times[at] = datetime.now(UTC)

        decoder = StreamDecoder(StreamCfg(id=str(run_id), url=str(source)), frame, stop_event=stop)
        decoder.finite = True
        decoder.recording_clock = "frame-pts-v1"
        decoder.require_recording_pts = True
        decoder.media_range = interval
        try:
            decoder.run()
            check_stop(stop)
            if decoder.failed or not decoder.frames_decoded:
                raise Unavailable("Could not decode the requested recording. Check CUDA, codec and recording timestamps.")
            decoded_start = decoder.first_recorded_media
            decoded_end = decoder.last_recorded_media + 1 / decoder.fps
            tolerance = max(0.05, 2 / decoder.fps)
            if interval is not None and (decoded_start - first > tolerance or last - decoded_end > tolerance):
                raise Unavailable("The recording ended before it covered the requested interval.")
            covered_start = first if decoded_start - first <= tolerance else decoded_start
            covered_end = last if last - decoded_end <= tolerance else min(last, decoded_end)
            return Capture(selected, windows, indexed_times, covered_start, covered_end)
        except BaseException:
            for path in directory.iterdir():
                path.unlink()
            directory.rmdir()
            raise


class Model:
    """Load the pinned release lazily, once, and validate each vector boundary."""
    def __init__(self, device: str):
        self.device = device
        self._lock = threading.Lock()
        self._encoder = None

    def encoder(self):
        with self._lock:
            if self._encoder is None:
                try:
                    self._encoder = AppearanceEmbedder(
                        device=self.device, dtype="float16" if self.device.startswith("cuda") else "float32")
                except Exception as exc:
                    log.exception("Could not load the pinned Appearance checkpoint")
                    raise Unavailable("The pinned SigLIP 2 Appearance encoder is unavailable.") from exc
        return self._encoder

    def embed_crops(self, paths: list[Path]) -> list[list[float]]:
        images = []
        try:
            for path in paths:
                with Image.open(path) as image:
                    images.append(image.convert("RGB"))
            encoder = self.encoder()
            values = encoder.embed_images(images).cpu().numpy()
            if len(values) != len(images):
                raise Unavailable("The Appearance encoder did not return a vector for every crop.")
            return [checked_vector(vector, encoder.dim).tolist() for vector in values]
        finally:
            for image in images:
                image.close()
