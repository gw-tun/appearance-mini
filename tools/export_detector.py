"""Export a detector to a TorchScript artefact the pipeline can load.

The detector runs IN-PROCESS, because it consumes CUDA-resident frames and
Windows has no CUDA IPC -- see doc/PLAN-SECOND-STAGE.md 9.1a. In-process means
under `transformers==4.57.1`, so it must not bring a dependency that fights the
pin. `rfdetr` and `ultralytics` each pull a training framework and either may
want a torch or transformers the embedder cannot have.

So the detector is exported once, offline, and the pipeline loads a file. That
buys four things at once: nothing added to requirements.in, weights pinned as a
file rather than as a package, a faster load, and `model_id` becoming the
artefact's content hash -- a real identifier, where a package version may not
reproduce.

    # A working default with no new dependencies: torchvision is already
    # pinned, so this runs in the project venv.
    python -m tools.export_detector --source torchvision:fasterrcnn_mobilenet_v3_large_fpn

    # Something better. Run this in a THROWAWAY venv that may depend on
    # whatever it likes, then point cv.model_path at the output.
    python -m tools.export_detector --source ultralytics:yolo26n.pt

THE CONTRACT the artefact must satisfy, which src/core/detector.py relies on:

    input :  (1, 3, H, W) float32 in [0, 1], on CUDA
    output:  (boxes[N, 4] float32 normalised xyxy, scores[N], labels[N] int64)

H is `cv.input_size` and W follows the source aspect -- 640x1138 for 16:9,
640x360 for portrait -- so the artefact must take any W, not one baked-in
square. Normalised boxes, because zones are normalised: a resolution change
must not silently move anything.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import pathlib
import sys

import torch

log = logging.getLogger("export-detector")


class _Normalise(torch.nn.Module):
    """Wraps a torchvision detector into the contract above.

    torchvision detectors take a list of (3, H, W) tensors and return a list of
    dicts with absolute-pixel boxes. Both halves of that are converted here, so
    the pipeline never has to know which family the artefact came from.
    """

    def __init__(self, model: torch.nn.Module, size: int) -> None:
        super().__init__()
        self.model = model
        self.size = float(size)
        """Kept for reference only; forward() reads the real input shape."""

    def forward(self, x: torch.Tensor):
        # Under scripting a torchvision detector returns (losses, detections),
        # where eager mode returns detections alone. Indexing [1] rather than
        # [0] is the difference between an artefact and a KeyError raised
        # inside a worker thread six steps later.
        out = self.model([x[0]])
        dets = out[1]
        boxes = dets[0]["boxes"]
        # Normalised by the ACTUAL input shape, not by a baked-in square. The
        # input is aspect-preserving now, so width and height differ, and
        # dividing both axes by one number would stretch every box.
        height = float(x.shape[-2])
        width = float(x.shape[-1])
        scale = torch.tensor([width, height, width, height],
                             dtype=boxes.dtype, device=boxes.device)
        return boxes / scale, dets[0]["scores"], dets[0]["labels"]


def _torchvision(name: str, weights: str, size: int):
    """Returns (model, labels).

    The labels come from the weights' own metadata, never from a list written
    out by hand. torchvision's COCO categories are 1-indexed over 91 entries
    with __background__ at 0, and a hand-kept 80-class list silently shifts
    every class by one -- which is not a crash, it is a detector that reports
    people as bicycles.
    """
    import torchvision

    factory = getattr(torchvision.models.detection, name, None)
    if factory is None:
        raise SystemExit(
            f"torchvision has no detector {name!r}. Try "
            f"fasterrcnn_mobilenet_v3_large_fpn (exports cleanly) or "
            f"retinanet_resnet50_fpn_v2."
        )
    kwargs = {} if weights.lower() == "none" else {"weights": weights}
    if weights.lower() == "none":
        log.warning("weights=none: this artefact detects NOTHING and exists only "
                    "to prove the export path works. Do not calibrate against it.")
        kwargs = {"weights": None, "weights_backbone": None}
    model = factory(**kwargs, box_score_thresh=0.01)

    labels: list[str] = []
    if weights.lower() != "none":
        try:
            enum = torchvision.models.get_model_weights(name)
            labels = list(getattr(enum, weights).meta["categories"])
        except Exception as exc:                            # noqa: BLE001
            log.warning("could not read class names from the weights: %s", exc)
    return model.eval(), labels


def export(source: str, out: pathlib.Path, size: int, weights: str) -> int:
    kind, _, name = source.partition(":")
    if kind != "torchvision":
        raise SystemExit(
            f"{kind!r} export is not automated here on purpose.\n\n"
            f"Install {kind} in a throwaway venv -- F:\\ai\\venvs\\export, say -- "
            f"load your weights there, and script or trace a module that\n"
            f"  takes  (1, 3, {size}, W) float32 in [0, 1] for any width W\n"
            f"         (the input keeps the source aspect; height is --size)\n"
            f"  returns (boxes[N,4] normalised xyxy, scores[N], labels[N])\n"
            f"then save it with torch.jit.save to {out}.\n\n"
            f"The contract is small precisely so that this is a short script "
            f"rather than a dependency."
        )

    model, labels = _torchvision(name, weights, size)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    # Moved BEFORE scripting, not after. Detectors carry precomputed anchor
    # buffers, and scripting on CPU freezes them there -- the artefact then
    # loads onto CUDA and dies mid-forward with a device mismatch, inside a
    # worker thread. `--verify-only` exists because that is exactly the kind
    # of failure that otherwise surfaces as a log line nobody is watching.
    wrapper = _Normalise(model.to(device), size).to(device).eval()

    log.info("scripting %s on %s", name, device)
    # Scripted, not traced: detectors have data-dependent control flow (NMS,
    # per-image loops), and a trace would silently bake in whatever the sample
    # input happened to produce.
    scripted = torch.jit.script(wrapper)

    out.parent.mkdir(parents=True, exist_ok=True)
    torch.jit.save(scripted, str(out))

    if labels:
        sidecar = out.with_suffix(out.suffix + ".labels.json")
        sidecar.write_text(json.dumps(labels, indent=0), encoding="utf-8")
        log.info("wrote %s (%d class names, index 1 = %r)",
                 sidecar.name, len(labels), labels[1] if len(labels) > 1 else "")
    else:
        log.warning("no class names written; src/core/detector.py will fall back "
                    "to a built-in list, which may not match this model")

    digest = hashlib.sha256(out.read_bytes()).hexdigest()[:16]
    log.info("wrote %s (%.1f MB)", out, out.stat().st_size / 2**20)
    log.info("model_id will be %s@%s", out.stem, digest)
    log.info("set cv.model_path: %s", out)
    return 0


def verify(path: pathlib.Path, size: int) -> int:
    """Load the artefact and check it against the contract.

    Worth its own step: a file that loads and returns the wrong shapes fails
    later, inside a worker thread, as a log line nobody is watching.
    """
    log.info("loading %s", path)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    module = torch.jit.load(str(path), map_location=device).eval()
    # Aspect-preserving, like the pipeline's own resize: 16:9 at this height.
    width = int(round(size * 16 / 9 / 2)) * 2
    x = torch.rand(1, 3, size, width, device=device)
    with torch.no_grad():
        boxes, scores, labels = module(x)

    problems = []
    if boxes.ndim != 2 or boxes.shape[-1] != 4:
        problems.append(f"boxes should be (N, 4), got {tuple(boxes.shape)}")
    if scores.ndim != 1 or labels.ndim != 1:
        problems.append(f"scores/labels should be (N,), got "
                        f"{tuple(scores.shape)}/{tuple(labels.shape)}")
    if len(boxes) and float(boxes.max()) > 1.5:
        problems.append(f"boxes look like pixels, not normalised "
                        f"(max {float(boxes.max()):.1f}) -- zones are normalised, "
                        f"so a resolution change would move every one of them")
    if problems:
        for p in problems:
            log.error(p)
        return 2

    sidecar = path.with_suffix(path.suffix + ".labels.json")
    if sidecar.exists():
        names = json.loads(sidecar.read_text(encoding="utf-8"))
        log.info("labels: %d, index 1 = %r", len(names), names[1])
    else:
        log.warning("no %s beside the artefact -- classes will be guessed",
                    sidecar.name)
    log.info("OK: %d detection(s) on %dx%d input, boxes normalised, device %s",
             len(boxes), size, width, device)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="export-detector")
    parser.add_argument("--source", default="torchvision:fasterrcnn_mobilenet_v3_large_fpn",
                        help="fasterrcnn_mobilenet_v3_large_fpn is the default "
                             "because it exports cleanly. ssdlite320 does NOT: "
                             "its anchor generator keeps a plain list of CPU "
                             "tensors that .to(device) cannot move, so the "
                             "artefact loads onto CUDA and dies mid-forward.")
    parser.add_argument("--out", default="models/detector.pt", type=pathlib.Path)
    parser.add_argument("--size", type=int, default=640,
                        help="must match cv.input_size")
    parser.add_argument("--weights", default="DEFAULT",
                        help="'DEFAULT' for pretrained COCO weights, or 'none' "
                             "to test the export path without downloading")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)

    logging.basicConfig(level=args.log_level.upper(),
                        format="%(levelname)-7s %(message)s")

    if args.verify_only:
        return verify(args.out, args.size)
    rc = export(args.source, args.out, args.size, args.weights)
    return rc or verify(args.out, args.size)


if __name__ == "__main__":
    sys.exit(main())
