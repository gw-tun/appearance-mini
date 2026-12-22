"""The object detector's model boundary: what goes in, what comes out, and
the one implementation that loads a file.

Split out of src/core/detect.py so the model can change without touching the
stage. `DetectStage` owns the queue, the rate limit, tracking, zones and the
writes; this module owns a frame-sized tensor becoming a list of boxes.

**The contract**, for any detector:

    in :  one (3, H, W) uint8 CUDA tensor -- the frame after `_resize`, so
          H == cv.input_size and W follows the source aspect (640x1138 for
          16:9, 640x360 for 9:16; a square input is the special case)
    out:  [(class_name, score, (x0, y0, x1, y1)), ...] with the box
          NORMALISED to [0, 1] by that frame's own width and height

Normalised because zones are: a resolution change must not silently move
anything.

**Imports only torch and the standard library**, and torch lazily. No
`psycopg`, no `db`: a detector test, an export check or a benchmark must run
without the database driver installed. See PLAN-SECOND-STAGE 9.1a and 9.5 for
why the model itself arrives as a serialised artefact rather than a package.
"""

from __future__ import annotations

import hashlib
import json
import logging
import pathlib
from typing import Protocol

log = logging.getLogger(__name__)

Box = tuple[float, float, float, float]
"""Normalised xyxy."""


def detector_input_width(width: int, height: int, input_height: int) -> int:
    """Preserve the source aspect ratio, rounding the detector width to an even pixel count."""
    return max(round(width * input_height / height / 2) * 2, 2)


class Detector(Protocol):
    """What `DetectStage` calls. For type checking only.

    Deliberately not `runtime_checkable`, and nothing isinstance-checks it:
    the stage accepts any object, a test may hand it `object()` when detection
    never runs, and `model_id` is read with `getattr(..., "model_id", "")`.
    A configured `cv.model_id` overrides the detector's own -- it is what the
    rows are stamped with, so an operator can pin it across re-exports.
    """

    model_id: str

    def detect(self, tensor, wanted: list[str],
               min_score: float) -> list[tuple[str, float, Box]]:
        """`tensor` per the module contract. `wanted` empty means every class;
        otherwise only those names. Scores below `min_score` are dropped."""
        ...


def use_legacy_executor() -> None:
    """Run TorchScript on the legacy graph executor, not the profiling one.

    The profiling executor records the shapes of the first runs and compiles
    a graph specialised to them. A detection graph's intermediate shapes
    depend on how many boxes survive, and a frame with NONE -- a black frame
    at stream start, and probably a deserted scene too, though only black and
    noise frames were measured -- specialises it into a graph that then
    raises "Global alloc not supported yet" on the frames that follow.
    `DetectStage` logs that and carries on, so the stream silently detects
    nothing. Measured on torch 2.14.0+cu132 with the Faster R-CNN artefact:

      profiling, black frame then 30 real:            30 of 30 calls raise
      profiling, 60 mixed (30% black), warmed first:  11 of 60 raise
      legacy executor, both sequences:                 0 raise, same boxes
      optimized_execution(False) per call:             0 raise, ~47% slower

    Warming up on a real frame does not help. Process-wide, and set before
    `torch.jit.load`; nothing else in this process runs TorchScript.

    `_jit_set_profiling_executor` is private torch API. If an upgrade removes
    it, this raises rather than quietly bringing the failure back -- the
    pinned torch has it, and tests/test_detector.py checks both sequences.
    """
    import torch

    setter = getattr(torch._C, "_jit_set_profiling_executor", None)
    if setter is None:
        raise RuntimeError(
            f"torch {torch.__version__} has no torch._C._jit_set_profiling_"
            f"executor. Without the legacy executor a frame with no detections "
            f"breaks the TorchScript detector; see "
            f"src/core/detector.py:use_legacy_executor before loading it.")
    setter(False)


def load_detector(cfg) -> TorchScriptDetector:
    """Load the serialised detector with the torch that is already installed.

    Deliberately not a package import. `rfdetr`, `ultralytics` and friends
    each pull a training framework, and any of them may want a `transformers`
    or `torch` the embedder cannot have. Exporting once, offline, in a
    throwaway venv turns that into a file -- and a file hash is a better
    `model_id` than a package version, because it actually reproduces.

    Loaded under the legacy TorchScript executor, so a frame with no
    detections cannot break the ones after it; see `use_legacy_executor`.

    See tools/export_detector.py.
    """
    import torch

    try:
        # Imported for its SIDE EFFECT, not for its API. A scripted detector
        # calls custom operators -- torchvision::nms among them -- and those
        # are registered by importing the library that defines them. Without
        # this, torch.jit.load raises "Unknown builtin op" from inside the
        # serialised graph, which reads as a corrupt artefact rather than a
        # missing import.
        #
        # The export tool never hit this because it imports torchvision to
        # build the model in the first place.
        import torchvision  # noqa: F401
    except ImportError:
        pass

    path = pathlib.Path(cfg.model_path)
    if not path.exists():
        raise RuntimeError(
            f"no detector artefact at {path}. Export one with "
            f"`python -m tools.export_detector --help`, or point cv.model_path "
            f"at an existing TorchScript file."
        )
    use_legacy_executor()
    module = torch.jit.load(str(path), map_location="cuda").eval()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]

    # The artefact carries its own class names. A detector and the names of
    # its classes are one thing; keeping them apart is what let a torchvision
    # model -- 1-indexed over 91 categories with __background__ at 0 -- be read
    # through an 80-class contiguous list, reporting every person as a bicycle
    # without anything failing.
    sidecar = path.with_suffix(path.suffix + ".labels.json")
    labels = None
    if sidecar.exists():
        labels = json.loads(sidecar.read_text(encoding="utf-8"))
    else:
        log.warning(
            "no %s beside %s; falling back to a built-in 80-class list. If "
            "this artefact is 1-indexed, every class will be off by one and "
            "nothing will say so. Re-export with tools.export_detector.",
            sidecar.name, path.name)
    return TorchScriptDetector(module, model_id=f"{path.stem}@{digest}",
                               labels=labels)


class TorchScriptDetector:
    """Adapter over a TorchScript detector.

    Takes the module contract's (3, H, W) uint8 CUDA tensor and hands the
    artefact (1, 3, H, W) float32 in [0, 1], on the same device. The artefact
    returns `(boxes[N,4] normalised xyxy, scores[N], labels[N])`, and labels
    become names through the `.labels.json` sidecar. The artefact's half of
    that contract lives in tools/export_detector.py, which produces it.
    """

    def __init__(self, module, model_id: str, labels: list[str] | None = None) -> None:
        self.module = module
        self.model_id = model_id
        self.labels = labels or COCO_CLASSES

    def detect(self, tensor, wanted: list[str], min_score: float):
        import torch

        with torch.no_grad():
            x = tensor.unsqueeze(0).float() / 255.0
            boxes, scores, labels = self.module(x)
        keep = scores >= min_score
        boxes, scores, labels = boxes[keep], scores[keep], labels[keep]
        # The single host crossing for this stage: a handful of boxes, never
        # pixels. tests/test_no_host_copies.py does not scan this module, so
        # the guard that the INPUT stays on the device is
        # tests/test_detector.py's contract test, not that lint.
        boxes = boxes.cpu().numpy()
        scores = scores.cpu().numpy()
        labels = labels.cpu().numpy()

        wanted_set = set(wanted)
        out = []
        for box, score, label in zip(boxes, scores, labels):
            idx = int(label)
            name = self.labels[idx] if 0 <= idx < len(self.labels) else str(idx)
            if wanted_set and name not in wanted_set:
                continue
            out.append((name, float(score), tuple(float(v) for v in box)))
        return out


COCO_CLASSES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train",
    "truck", "boat", "traffic light", "fire hydrant", "stop sign",
    "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
    "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella", "handbag",
    "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard",
    "tennis racket", "bottle", "wine glass", "cup", "fork", "knife", "spoon",
    "bowl", "banana", "apple", "sandwich", "orange", "broccoli", "carrot",
    "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote",
    "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear",
    "hair drier", "toothbrush",
]
"""The fallback when an artefact has no sidecar: contiguous, 80 classes,
0-indexed. Wrong for torchvision's own detectors, which is why it is a
fallback and loudly logged."""
