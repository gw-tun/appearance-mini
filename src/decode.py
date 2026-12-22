"""Zero-copy decode: PyAV demux (CPU, compressed packets only) -> NVDEC -> VRAM.

No `.cpu()`, `.numpy()`, `.item()` or `.tolist()` may appear in this module.
Frames leave here as torch uint8 tensors on CUDA and stay there until the
matcher.

Two hazards inherited from PyNvVideoCodec, documented in nvdec_source.py and
handled here:

1. LIFETIME. A DecodedFrame is a view owned by the decoder and its CUDA
   context. StreamDecoder holds the decoder for the life of the thread.
2. SURFACE RECYCLING. Frames alias a finite output surface pool and are
   overwritten in place as decoding continues, silently. Every frame is cloned
   before it is handed on, because ClipBuffer holds many at once.

DLPack capsules are single-use, so torch.from_dlpack() is called exactly once
per frame, here.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

import av
import numpy as np
import torch
from av.bitstream import BitStreamFilterContext

from . import cuda_dlls  # noqa: F401  -- must precede PyNvVideoCodec
import PyNvVideoCodec as nvc

from .config import StreamCfg

log = logging.getLogger(__name__)

# PyAV codec name -> NVDEC codec id. Anything absent is unsupported by NVDEC.
_CODEC_MAP = {
    "h264": nvc.cudaVideoCodec.H264,
    "hevc": nvc.cudaVideoCodec.HEVC,
    "mpeg4": nvc.cudaVideoCodec.MPEG4,
    "mpeg2video": nvc.cudaVideoCodec.MPEG2,
    "mpeg1video": nvc.cudaVideoCodec.MPEG1,
    "vp8": nvc.cudaVideoCodec.VP8,
    "vp9": nvc.cudaVideoCodec.VP9,
    "av1": nvc.cudaVideoCodec.AV1,
    "vc1": nvc.cudaVideoCodec.VC1,
}

# Annex-B NAL start codes, four-byte form first so the test is unambiguous.
_START_CODES = (bytes([0, 0, 0, 1]), bytes([0, 0, 1]))

# Containers that carry length-prefixed NAL units (avcC / hvcC extradata, i.e.
# MP4 and MKV) need converting to Annex-B before NVDEC will accept them.
# Without this the decoder consumes every packet and silently returns no
# frames -- no error, just an empty pipeline.
_ANNEXB_BSF = {"h264": "h264_mp4toannexb", "hevc": "hevc_mp4toannexb"}

FrameSink = Callable[[float, torch.Tensor, float | None], None]
"""(stream seconds, (3,H,W) uint8 cuda, media seconds or None).

The third argument is the position in the source file, or None for a live
source, where there is no recording to seek back into. See _session().
"""
"""Called as sink(pts_seconds, frame) with frame (3, H, W) uint8 on CUDA."""


def _needs_annexb(stream) -> bool:
    """avcC and hvcC extradata both begin with configurationVersion == 1."""
    extradata = stream.codec_context.extradata
    return bool(extradata) and extradata[0] == 1


def _oob_parameter_sets(stream) -> np.ndarray | None:
    """Annex-B SPS/PPS held out of band, as RTSP delivers them.

    FFmpeg parses sprop-parameter-sets out of the SDP into extradata and does
    not repeat them in the packet stream, so NVDEC is never configured and
    decodes every packet into nothing -- no error, no frames, no clue.
    Returns the parameter sets to inject in band, or None if the stream
    already carries them itself.
    """
    extradata = stream.codec_context.extradata
    if not extradata or extradata[0] == 1:   # empty, or avcC/hvcC (the BSF handles those)
        return None
    if not any(extradata.startswith(code) for code in _START_CODES):
        return None
    return np.frombuffer(bytes(extradata), dtype=np.uint8)


def _packet_data(packet: av.Packet, buf: np.ndarray) -> nvc.PacketData:
    """Wrap a demuxed packet for NVDEC. `buf` must outlive the Decode() call."""
    pkt = nvc.PacketData()
    pkt.bsl = int(buf.size)
    pkt.bsl_data = int(buf.ctypes.data)
    if packet.pts is not None:
        pkt.pts = int(packet.pts)
    return pkt


def _measured_rate(url: str, packets: int = 4000) -> float | None:
    """The true frame rate, read off the packets, or None if they will not say.

    A short prefix is enough: the spacing is what matters, not the count, and a
    recorder that writes a steady 20 fps says so in its first ten seconds. The
    container is opened separately and closed again -- the caller's is mid-use,
    and seeking it back to the start to probe would be a worse trade than one
    extra open of a local file.
    """
    try:
        with av.open(url) as probe:
            stream = probe.streams.video[0]
            tb = float(stream.time_base) if stream.time_base else 0.0
            if not tb:
                return None
            seen = []
            for pkt in probe.demux(stream):
                if pkt.pts is None:
                    continue
                seen.append(float(pkt.pts * tb))
                if len(seen) >= packets:
                    break
    except Exception:                                    # noqa: BLE001
        return None
    if len(seen) < 8:
        return None
    # SPAN OVER COUNT, and not the median gap, which was the first thing tried
    # and reported 25.0 for a file that delivers 20. These recordings are not
    # uniformly slow: most packets sit 0.04 s apart, at the advertised 25, and
    # a periodic gap swallows the difference. The typical gap therefore says 25
    # and the elapsed time says 20, and 20 is what a clip window and a duration
    # are measured in. Only the average sees it.
    span = seen[-1] - seen[0]
    if span <= 0:
        return None
    rate = (len(seen) - 1) / span
    return rate if 1.0 <= rate <= 240.0 else None


class StreamDecoder(threading.Thread):
    """One camera or file. Owns a thread, a demuxer and an NVDEC session."""

    def __init__(
        self,
        cfg: StreamCfg,
        sink: FrameSink,
        gpu_id: int = 0,
        stop_event: threading.Event | None = None,
        on_open=None,
    ) -> None:
        super().__init__(name=f"decode-{cfg.id}", daemon=True)
        self.cfg = cfg
        self.sink = sink
        self.gpu_id = gpu_id
        self.device = torch.device(f"cuda:{gpu_id}")
        self.stop_event = stop_event or threading.Event()
        self.finite = False
        self.failed = False
        self.failure_reason: str | None = None
        self.url_resolver = None
        self.on_connection_error = None
        self.last_frame_at = None
        self.on_open = on_open
        self.recording_clock = "legacy"
        self.resume_start = None
        self.seek_safe = False
        self.on_seek_failure = None
        """Called once a session is open, with fps and frame size known.

        A caller that wants those has to wait for them: they come from the
        container, which is not opened until the thread runs, so anything
        read immediately after start() sees nothing.
        """
        self.frames_decoded = 0
        self._timeline = 0.0
        self._media_origin = 0.0
        """Where this session's media clock starts on the stream clock.

        A file read twice, or a source that reconnects, must not rewind the
        timeline it has already emitted -- clip windows are ordered by it."""
        """Monotonic seconds since this stream started, carried across
        reconnects. See _session() for why packet PTS is not used."""
        self._last_frame_wall: float | None = None
        self.fps: float = 0.0
        """Frame rate of the most recent session, for the index."""

        self.size: tuple[int, int] | None = None
        """(width, height) of the most recent session."""

        self.ended = threading.Event()
        """Set when a non-looping file source reaches EOF."""

    # -- lifecycle -----------------------------------------------------------

    def stop(self) -> None:
        self.stop_event.set()

    def run(self) -> None:
        backoff = 1.0
        while not self.stop_event.is_set():
            try:
                self._session()
                if self.stop_event.is_set():
                    return
                if self.finite or (self.cfg.is_file and not self.cfg.loop):
                    log.info("[%s] end of file after %d frames",
                             self.cfg.id, self.frames_decoded)
                    self.ended.set()
                    return
                backoff = 1.0  # a clean session resets the backoff
            except Exception as exc:
                if self.finite:
                    self.failed = not self.stop_event.is_set()
                    self.failure_reason = f"{type(exc).__name__}: {exc}"[:1000]
                    self.ended.set()
                    log.exception("[%s] recording analysis failed after %d frame(s)",
                                  self.cfg.id, self.frames_decoded)
                    return
                if self.on_connection_error:
                    self.on_connection_error()
                if self.url_resolver is not None:
                    log.warning("[%s] managed stream disconnected; retrying in %.0fs", self.cfg.id, backoff)
                else:
                    log.exception("[%s] stream failed, reconnecting in %.0fs",
                                  self.cfg.id, backoff)
                if self.stop_event.wait(backoff):
                    return
                backoff = min(backoff * 2, 30.0)
                continue
            if self.on_connection_error:
                self.on_connection_error()
            log.info("[%s] stream ended, reconnecting in %.0fs", self.cfg.id, backoff)
            if self.stop_event.wait(backoff):
                return

    # -- one connection ------------------------------------------------------

    def _open(self) -> av.container.InputContainer:
        options: dict[str, str] = {}
        url = self.url_resolver(self.stop_event) if self.url_resolver else self.cfg.url
        if url.startswith(("rtsp://", "rtsps://")):
            # TCP avoids the packet loss that shreds an H.264 stream over UDP,
            # and the timeout keeps a dead camera from wedging the thread.
            options = {"rtsp_transport": "tcp", "stimeout": "5000000"}
        if self.url_resolver:
            return av.open(url, options=options, timeout=(45.0, 45.0) if self.finite else (5.0, 5.0))
        return av.open(url, options=options)

    def _decode(self, decoder, bsf, packet: av.Packet,
                parameter_sets: np.ndarray | None = None):
        """Yield DecodedFrames for one demuxed packet.

        The numpy view must stay alive across Decode(), which reads through the
        raw pointer -- hence the local `buf` binding rather than an inline call.
        """
        for pkt in (bsf.filter(packet) if bsf is not None else (packet,)):
            buf = np.frombuffer(bytes(pkt), dtype=np.uint8)
            if buf.size == 0:
                continue
            if parameter_sets is not None:
                buf = np.concatenate((parameter_sets, buf))
                parameter_sets = None
            yield from decoder.Decode(_packet_data(pkt, buf))

    def _session(self) -> None:
        torch.cuda.set_device(self.device)
        with self._open() as container:
            stream = container.streams.video[0]
            stream.thread_type = "NONE"  # PyAV must not decode; it only demuxes
            codec_name = stream.codec_context.name
            if codec_name not in _CODEC_MAP:
                raise RuntimeError(
                    f"codec {codec_name!r} has no NVDEC mapping; "
                    f"supported: {sorted(_CODEC_MAP)}"
                )
            # The clip timeline is derived from decoded frame order and the
            # stream's frame rate, NOT from packet PTS. Packet PTS is not fit
            # for this purpose:
            #   - Packets arrive in decode order while PTS is presentation
            #     order, so with B-frames the deltas go negative. Measured on
            #     this host's own RTSP feeds: -6000, -3000, +6000, +18000 ticks.
            #   - A source can emit degenerate timestamps entirely. One of the
            #     four MediaMTX paths advanced PTS by exactly 1 tick (1/90000 s)
            #     per packet from a negative start, which made ClipBuffer's
            #     window never expire and grew it without bound until the
            #     process ran out of VRAM.
            # Frame index over frame rate is monotonic by construction and
            # identical for a file read flat out or the same content live.
            # THREE SOURCES, in order, because this number is not cosmetic: it
            # IS the timeline. `frame_seconds` below builds every clip boundary
            # from it, `seconds` in the ledger divides by it, and dwell() and
            # near_dwell() are measured in the media time it defines. Guessing
            # 30 for 25fps footage does not fail -- it silently reports every
            # duration 20% short, so a three-minute loiter records as 2:24.
            #
            # `average_rate` is computed from the container's frame count and
            # duration, and an mp4 muxed by a camera recorder often carries
            # neither: these HEVC files report None. `guessed_rate` is ffmpeg's
            # own estimate and `base_rate` comes from the codec time base --
            # both say 25 where average_rate says nothing.
            fps = 0.0
            for source, rate in (("average_rate", stream.average_rate),
                                 ("guessed_rate", stream.guessed_rate),
                                 ("base_rate", stream.base_rate)):
                candidate = float(rate) if rate else 0.0
                if 1.0 <= candidate <= 240.0:
                    fps = candidate
                    if source != "average_rate":
                        log.info("[%s] no average_rate; using %s = %g fps",
                                 self.cfg.id, source, fps)
                    break
            # MEASURED, when the container will not say. `average_rate` is
            # frames over duration and these camera files carry neither, so the
            # loop above falls through to `guessed_rate` -- which said 25 for a
            # file holding an honest 20.000 fps. That is not a rounding error:
            # it made every duration 20% short and the media clock drift
            # eleven minutes over a single recording.
            #
            # The packets know. Reading a couple of hundred of them costs
            # milliseconds on a local file and settles the question, so it is
            # preferred over any advertised number whenever the two disagree by
            # more than a few percent. Only for files: a live source has no
            # beginning to sample and its timestamps are the ones this module
            # spends fifty lines explaining it cannot trust.
            if self.cfg.is_file:
                measured = _measured_rate(self.cfg.url)
                if measured and (not fps or abs(measured - fps) / fps > 0.02):
                    log.warning("[%s] container advertises %g fps, the packets "
                                "measure %.3f -- using the measurement. Every "
                                "duration would otherwise be %.0f%% out",
                                self.cfg.id, fps or 0, measured,
                                abs(1 - (fps or measured) / measured) * 100)
                    fps = measured

            if not fps:
                # Now it really is a guess, and it says so.
                log.warning("[%s] no usable frame rate in the container, "
                            "assuming 30 -- every duration this stream reports "
                            "will be wrong if that is not the true rate",
                            self.cfg.id)
                fps = 30.0
            frame_seconds = 1.0 / fps

            # A reconnect is a real gap in the content. Advance the timeline by
            # the downtime so the frames either side are not treated as
            # contiguous and folded into one clip.
            if self._last_frame_wall is not None:
                gap = max(0.0, time.monotonic() - self._last_frame_wall)
                self._timeline += gap
                log.info("[%s] resuming timeline after %.1fs gap", self.cfg.id, gap)
            self._media_origin = self._timeline

            log.info("[%s] open %s %dx%d %gfps %s", self.cfg.id, codec_name,
                     stream.codec_context.width, stream.codec_context.height,
                     fps, self.cfg.url)

            parameter_sets = _oob_parameter_sets(stream)
            if parameter_sets is not None:
                log.debug("[%s] injecting %d bytes of out-of-band SPS/PPS",
                          self.cfg.id, parameter_sets.size)
            needs_parameter_sets = parameter_sets is not None

            bsf = None
            if codec_name in _ANNEXB_BSF and _needs_annexb(stream):
                bsf = BitStreamFilterContext(_ANNEXB_BSF[codec_name], in_stream=stream)
                log.debug("[%s] applying %s", self.cfg.id, _ANNEXB_BSF[codec_name])

            decoder = nvc.CreateDecoder(
                gpuid=self.gpu_id,
                codec=_CODEC_MAP[codec_name],
                usedevicememory=True,
                outputColorType=nvc.OutputColorType.RGBP,
            )

            wall_start = time.perf_counter()
            media_start: float | None = None

            # Position in THIS session's media, reset here on purpose.
            #
            # `self._timeline` cannot serve: it never resets, so a looping file
            # reads 900 s when it is 265 s into its second pass, and a
            # reconnect adds the downtime deliberately. Either way
            # `stream_ts % duration` is wrong exactly where someone would use
            # it -- to seek back to the frame -- and it fails by showing a
            # confident picture of a different moment.
            #
            # ...WHICH IS WHY IT NOW READS THE FILE'S OWN TIMESTAMPS. Frame
            # count over frame rate is exact only when the rate is, and on
            # these camera recordings it is not: the container advertises 25
            # fps and holds 20, so a counted timeline ran 20% slow and the
            # error grew without bound. Measured on one file -- 96,661 frames
            # over 4,833 s, an honest 20.000 fps -- the drift reached ELEVEN
            # MINUTES by frame 66,000. Every clip from it seeked to a frame
            # eleven minutes from the one the detector had analysed, and drew
            # boxes for a busy moment onto an empty road.
            #
            # A file's PTS are trustworthy; it is a live source's that are not,
            # and every warning above is about those. So a file takes its media
            # clock from the container and a network source keeps the counter.
            # `_media_ok` falls back the moment the timestamps stop making
            # sense, because a silently wrong clock is what this replaces.
            media_seconds = 0.0
            pts_origin = stream.start_time or 0
            time_base = float(stream.time_base) if stream.time_base else 0.0
            use_media_pts = bool((self.cfg.is_file or self.finite) and time_base)
            last_media = -1.0
            self.fps = fps
            self.size = (stream.codec_context.width, stream.codec_context.height)
            if self.on_open is not None:
                try:
                    self.on_open(self)
                except Exception:                    # noqa: BLE001
                    log.exception("[%s] on_open callback failed", self.cfg.id)

            if self.recording_clock == "frame-pts-v1":
                from .recording_decode import recording_frames
                def decode_packet(packet):
                    nonlocal needs_parameter_sets
                    result = self._decode(decoder, bsf, packet,
                                          parameter_sets if needs_parameter_sets else None)
                    needs_parameter_sets = False
                    return result
                try:
                    for frame, media, safe in recording_frames(container, stream, decoder, decode_packet,
                            self.stop_event, fps, self.resume_start, nvc.PacketData(),
                            require_timestamps=getattr(self, "require_recording_pts", False),
                            recording_duration=getattr(self, "recording_duration", None),
                            media_range=getattr(self, "media_range", None)):
                        self.seek_safe = safe
                        if not hasattr(self, "first_recorded_media"):
                            self.first_recorded_media = media
                        self.last_recorded_media = media
                        self._timeline = media
                        self._last_frame_wall = time.monotonic()
                        t = torch.from_dlpack(frame)
                        torch.cuda.synchronize(self.device)
                        t = t.clone()
                        assert t.is_cuda and t.dtype == torch.uint8 and t.ndim == 3
                        self.frames_decoded += 1
                        self.last_frame_at = time.monotonic()
                        self.sink(media, t, media)
                except Exception:
                    if self.resume_start is not None and self.on_seek_failure:
                        self.on_seek_failure()
                    raise
                return

            for packet in container.demux(stream):
                if self.stop_event.is_set():
                    return
                if packet.dts is None and packet.pts is None:
                    continue  # flush sentinel from PyAV
                frames = self._decode(
                    decoder, bsf, packet,
                    parameter_sets if needs_parameter_sets else None,
                )
                # Cleared per packet, not per frame: NVDEC needs several
                # packets before it emits anything, so a frame-scoped reset
                # would re-inject the parameter sets on every packet until the
                # first frame appeared.
                needs_parameter_sets = False

                # One packet can carry more than one frame; the packet's own
                # stamp belongs to the first, and the rest follow at the frame
                # interval. Better than giving them all one instant.
                packet_media = None
                if use_media_pts and packet.pts is not None:
                    packet_media = float((packet.pts - pts_origin) * time_base)
                    if packet_media < last_media or packet_media < 0.0:
                        # Non-monotonic or negative: the assumption this rests
                        # on has failed, so stop leaning on it rather than
                        # emit a clock that goes backwards.
                        log.warning("[%s] file timestamps went backwards at "
                                    "%.3f; falling back to the frame counter",
                                    self.cfg.id, packet_media)
                        use_media_pts = False
                        packet_media = None

                for offset, frame in enumerate(frames):
                    if packet_media is not None:
                        media = packet_media + offset * frame_seconds
                        last_media = media
                        # The stream clock follows the media clock for a file,
                        # so a clip's window and the moment it can be seeked to
                        # are the same number. `_origin` keeps it climbing
                        # across a loop or a reconnect, which is the one thing
                        # `self._timeline` was protecting.
                        pts = self._media_origin + media
                    else:
                        pts = self._timeline
                        media = media_seconds if self.cfg.is_file else None
                    self._timeline = max(self._timeline + frame_seconds, pts)
                    media_seconds += frame_seconds
                    self._last_frame_wall = time.monotonic()

                    t = torch.from_dlpack(frame)      # single-use capsule
                    torch.cuda.synchronize(self.device)
                    t = t.clone()                     # break aliasing with the pool
                    assert t.is_cuda and t.dtype == torch.uint8 and t.ndim == 3, \
                        f"[{self.cfg.id}] bad frame: {t.shape} {t.dtype} {t.device}"
                    self.frames_decoded += 1
                    self.last_frame_at = time.monotonic()

                    if self.cfg.realtime and self.cfg.is_file:
                        if media_start is None:
                            media_start = pts
                        lag = (pts - media_start) - (time.perf_counter() - wall_start)
                        if lag > 0:
                            time.sleep(lag)

                    self.sink(pts, t, media)
