"""Short, browser-playable previews of recorded video (including AVI sources)."""
from fractions import Fraction
import hashlib
import pathlib
import threading
import uuid

from .thumbnails import Busy, NoRecording


class PlaybackService:
    def __init__(self, directory="thumbnails/playback"):
        self.directory = pathlib.Path(directory)
        self.slots = threading.BoundedSemaphore(2)
        self.publish_lock = threading.Lock()

    def get(self, source: pathlib.Path, start: float, duration: float) -> pathlib.Path:
        if not source.is_file():
            raise NoRecording("The recorded video is unavailable on this server.")
        stat = source.stat()
        key = hashlib.sha256(f"v2|{source}|{stat.st_mtime_ns}|{stat.st_size}|{start:.3f}|{duration:.3f}".encode()).hexdigest()
        self.directory.mkdir(parents=True, exist_ok=True)
        result = self.directory / f"{key}.mp4"
        if result.is_file():
            return result
        if not self.slots.acquire(timeout=20):
            raise Busy("Video previews are busy. Please try again shortly.")
        temporary = self.directory / f"{key}-{uuid.uuid4().hex}.mp4"
        try:
            if result.is_file():
                return result
            import av
            with av.open(str(source)) as recording:
                stream = recording.streams.video[0]
                stream.thread_count = 2
                origin = float((stream.start_time or 0) * stream.time_base)
                recording.seek(int((origin + start) / stream.time_base), stream=stream, backward=True)
                frames = 0
                last_pts = -1
                with av.open(str(temporary), mode="w", options={"movflags": "+faststart"}) as output:
                    encoder = output.add_stream("libx264", rate=stream.average_rate or 25)
                    scale = min(1, 960 / max(stream.width, stream.height))
                    encoder.width = max(2, int(stream.width * scale) // 2 * 2)
                    encoder.height = max(2, int(stream.height * scale) // 2 * 2)
                    encoder.pix_fmt = "yuv420p"
                    encoder.codec_context.time_base = Fraction(1, 90000)
                    encoder.thread_count = 2
                    encoder.options = {"preset": "veryfast", "crf": "23", "bf": "0"}
                    for frame in recording.decode(stream):
                        if frame.pts is None:
                            continue
                        at = float(frame.pts * frame.time_base) - origin
                        if at < start:
                            continue
                        if at >= start + duration:
                            break
                        pts = round((at - start) * 90000) if frames else 0
                        if pts <= last_pts:
                            continue
                        frame = frame.reformat(width=encoder.width, height=encoder.height, format="yuv420p")
                        # Let x264 choose its own GOP; source AVI picture types
                        # can otherwise produce out-of-order output DTS.
                        frame.pict_type = av.video.frame.PictureType.NONE
                        # A sparse source may have no frame exactly at start.
                        # Anchor the first available image at zero so the MP4
                        # duration and browser's seek slider share one clock.
                        frame.pts = pts
                        last_pts = pts
                        frame.time_base = Fraction(1, 90000)
                        for packet in encoder.encode(frame):
                            output.mux(packet)
                        frames += 1
                    for packet in encoder.encode():
                        output.mux(packet)
                if not frames:
                    raise NoRecording("This moment is outside the available recording.")
            with self.publish_lock:
                # A browser range request and a second reader can render the
                # same preview concurrently. Publish once so active readers
                # keep a stable file and ETag.
                if not result.is_file():
                    temporary.replace(result)
                # Cache accounting excludes in-progress files that other
                # renderer threads may rename or remove at any moment.
                files = []
                for path in self.directory.glob("*.mp4"):
                    if "-" in path.stem:
                        continue
                    try:
                        files.append((path, path.stat()))
                    except FileNotFoundError:
                        continue
                files.sort(key=lambda item: item[1].st_mtime, reverse=True)
                total = 0
                for path, metadata in files:
                    total += metadata.st_size
                    if total > 512 * 2**20 and path != result:
                        try:
                            path.unlink()
                        except OSError:
                            pass  # Another response may still be serving it on Windows.
            return result
        except (NoRecording, Busy):
            raise
        except Exception as exc:
            raise NoRecording("Could not prepare this video preview.") from exc
        finally:
            temporary.unlink(missing_ok=True)
            self.slots.release()
