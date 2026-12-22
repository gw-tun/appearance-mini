import logging
import pathlib
import time

from .errors import CoreError

log = logging.getLogger(__name__)


class UploadRejected(CoreError):
    """The file is not something this pipeline can decode. HTTP: 400."""


def probe(path: pathlib.Path) -> dict:
    """Confirm this is decodable video, and report what it is.

    PyAV rather than NVDEC: it is already a dependency, it opens the container
    without touching the GPU, and it fails with a readable message. A file that
    passes here can still fail on NVDEC -- an exotic codec, for instance -- but
    the common cases (not video at all, truncated, no video stream) are caught
    before a source is ever registered.
    """
    import av

    started = time.perf_counter()
    try:
        with av.open(str(path)) as container:
            video = next((s for s in container.streams if s.type == "video"), None)
            if video is None:
                raise UploadRejected("the file contains no video stream")
            duration = (float(container.duration) / av.time_base
                        if container.duration else None)
            meta = {
                "duration_seconds": round(duration, 2) if duration else None,
                "width": video.codec_context.width or None,
                "height": video.codec_context.height or None,
            }
    except UploadRejected:
        raise
    except Exception as exc:                        # noqa: BLE001
        raise UploadRejected(f"could not decode the file: {exc}") from exc

    log.debug("probed %s in %.0f ms", path.name,
              (time.perf_counter() - started) * 1000)
    return meta
