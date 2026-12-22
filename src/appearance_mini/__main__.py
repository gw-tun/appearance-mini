"""Start the Appearance Mini service on loopback."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

import uvicorn

from ..config import load
from ..core.appearance import DEFAULT_MODEL, AppearanceEmbedder
from ..core.device import resolve
from .api import create_app
from .database import Database
from .library import Library
from .on_demand import OnDemand
from .pipeline import CudaCapture, Model
from .search import IndexedSearch
from .worker import Worker


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.yaml", help="Appearance Mini config with the detector path")
    parser.add_argument("--data-dir", default=Path("data"), type=Path, help="Managed video and crop files for this local instance")
    parser.add_argument("--port", type=int, default=8098)
    parser.add_argument("--demo", action="store_true", help="Use the bundled labeled sample with CPU SigLIP 2")
    parser.add_argument("--dsn", default=os.environ.get("APPEARANCE_MINI_DSN"),
                        help="Dedicated PostgreSQL connection string (or APPEARANCE_MINI_DSN).")
    parser.add_argument("--no-sources", action="store_true",
                        help="Compatible with Semantic VA. Mini does not autostart configured sources.")
    args = parser.parse_args(argv)
    dsn = args.dsn
    if not dsn:
        parser.error("Provide --dsn or set APPEARANCE_MINI_DSN to the dedicated PostgreSQL database.")
    cfg = load(args.config)
    directory = args.data_dir.resolve()
    if args.demo:
        directory = directory / "demo"
    media, crops = directory / "recordings", directory / "crops"
    for path in (media, crops):
        path.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            parser.error("Use actual managed directories for recordings and crops.")
    clip = cfg.clips
    if not 0 < clip.stride_seconds <= clip.window_seconds:
        parser.error("Clip stride must be positive and no greater than the window.")
    demo = None
    if args.demo:
        from .demo import DemoCapture, DEMO_HASH, DEMO_LABELS, DEMO_STRIDE, DEMO_WINDOW

        demo = DemoCapture(crops)
        capture = demo
        window = DEMO_WINDOW
        device = "cpu"
        database = Database(dsn, schema="appearance_mini_demo")
        processing = ["labeled-demo-v1", DEMO_HASH, DEMO_LABELS, DEMO_WINDOW, DEMO_STRIDE]
    else:
        capture = CudaCapture(cfg.cv, crops, window=clip.window_seconds, stride=clip.stride_seconds)
        window = clip.window_seconds
        device, _dtype = resolve(cfg.model.device, "float16")
        database = Database(dsn)
        detector_path = Path(cfg.cv.model_path)
        detector_identity = None
        if detector_path.is_file():
            from hashlib import file_digest

            with detector_path.open("rb") as detector:
                detector_identity = file_digest(detector, "sha256").hexdigest()
        processing = [cfg.cv.model_dump(), clip.window_seconds, clip.stride_seconds, detector_identity]
    model = Model(device)
    query_model = model if device == "cpu" else Model("cpu")
    library = Library(database, media, capture, model, window=window,
                      upload_limit=cfg.web.max_upload_bytes)
    indexed = IndexedSearch(database, model, cfg.index.appearance_cache_ttl_seconds,
                            cfg.index.appearance_cache_max_bytes)
    demand = OnDemand(database, library, query_model, cfg.on_demand.threshold)
    worker = Worker(database, library, demand)
    signature = sha256(json.dumps(
        [*processing, DEFAULT_MODEL, AppearanceEmbedder._DEFAULT_REVISION], sort_keys=True).encode()).hexdigest()
    app = create_app(database, library, indexed, demand, worker, signature, directory / "playback", demo=demo)
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
