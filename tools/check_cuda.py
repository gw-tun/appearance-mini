"""Check the actual CUDA decoder, detector and optionally the pinned SigLIP 2."""
import argparse
import gc
from importlib.metadata import version
import logging
import os
from pathlib import Path
import sys
from threading import Event

from src.config import StreamCfg, load
from src.core.device import resolve

ROOT = Path(__file__).resolve().parents[1]
SUCCESS_MESSAGE = "CUDA preflight passed."


def verify(config: Path, *, check_model: bool = False):
    import torch

    cfg = load(config)
    if cfg.model.device != "cuda":
        raise RuntimeError("Use model.device: cuda for the full CUDA workflow.")
    resolve("cuda", "float16")
    print(f"GPU: {torch.cuda.get_device_name(0)}")
    print(f"PyTorch: {torch.__version__}, CUDA: {torch.version.cuda}")
    # Windows DLL registration occurs in the actual decoder import.
    from src.decode import StreamDecoder
    from src.cuda_dlls import CUDA12_BIN
    from src.core.detect import _resize
    from src.core.detector import load_detector
    from src.appearance_mini.demo import DEMO_FILE

    print(f"PyNvVideoCodec: {version('PyNvVideoCodec')}")
    if CUDA12_BIN:
        print(f"NVDEC CUDA runtime: {CUDA12_BIN}")
    detector = load_detector(cfg.cv)
    configured = set(cfg.cv.classes)
    missing = configured - set(detector.labels)
    if missing:
        logging.warning("Detector does not contain configured classes: %s", ", ".join(sorted(missing)))
    print(f"Detector: {detector.model_id}")
    stop = Event()
    frames = 0
    probe_image = None

    def receive(_pts, frame, _media):
        nonlocal frames, probe_image
        if not frame.is_cuda or frame.dtype != torch.uint8:
            raise RuntimeError("NVDEC did not provide a CUDA uint8 frame.")
        if frames == 0:
            resized, _ = _resize(frame, cfg.cv.input_size)
            detector.detect(resized, cfg.cv.classes, cfg.cv.min_score)
            if check_model:
                from PIL import Image

                probe_image = Image.fromarray(frame.cpu().numpy().transpose(1, 2, 0))
        frames += 1

    decoder = model = None
    try:
        decoder = StreamDecoder(StreamCfg(id="appearance-preflight", url=str(DEMO_FILE)), receive, stop_event=stop)
        decoder.finite = True
        decoder.recording_clock = "frame-pts-v1"
        decoder.require_recording_pts = True
        decoder.media_range = (0.0, 2.0)
        decoder.run()
        if decoder.failed or not frames:
            raise RuntimeError(f"NVDEC failed to deliver a frame: {decoder.failure_reason or 'no frames decoded'}")
        torch.cuda.synchronize()
        print(f"NVDEC and TorchScript forward pass OK ({frames} decoded frames).")

        if check_model:
            from src.core.appearance import AppearanceEmbedder
            from src.core.appearance_references import checked_vector

            # Release the detector and decoder before allocating the model.
            decoder = detector = None
            torch.cuda.empty_cache()
            model = AppearanceEmbedder(device="cuda", dtype="float16")
            images = model.embed_images([probe_image]).cpu().numpy()
            texts = model.embed_texts(["a large white rabbit"]).cpu().numpy()
            checked_vector(images[0], model.dim)
            checked_vector(texts[0], model.dim)
            print(f"SigLIP 2: {model.model_id} ({model.dim} dimensions), image and text inference OK.")
    finally:
        # Finish device work while the CUDA context is still alive. The
        # successful completion message must follow all probe cleanup.
        torch.cuda.synchronize()
        decoder = detector = None
        if model is not None:
            model.close()
        if probe_image is not None:
            probe_image.close()
        gc.collect()
        torch.cuda.empty_cache()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    parser.add_argument("--model", action="store_true", help="Also load SigLIP 2 and run the image and text towers.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    try:
        verify(args.config, check_model=args.model)
    except Exception as exc:
        print(f"CUDA preflight failed: {exc}", file=sys.stderr)
        return 1
    print(SUCCESS_MESSAGE, flush=True)
    return 0


if __name__ == "__main__":
    status = main()
    if status == 0 and os.name == "nt":
        # This short-lived probe has no persistent state, and verify() has
        # already synchronized and released its GPU objects. Avoid Python
        # module finalization ordering across the native CUDA extensions.
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    raise SystemExit(status)
