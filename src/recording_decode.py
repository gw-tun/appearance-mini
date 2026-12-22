"""Timestamp-preserving file resume, independent of CUDA allocation.

NVDEC returns display timestamps via DecodedFrame.getPTS(); packet arrival
timestamps cannot identify reordered output frames. Only new imports use this
clock. Legacy imports keep their original decoder timing until completed.
"""
import math


def recording_frames(container, stream, decoder, decode_packet, stop, fps, resume_start=None,
                     flush_packet=None, *, require_timestamps=False, recording_duration=None,
                     media_range=None):
    """Yield (frame, original media seconds, safe-to-seek) from a file.

    For a bounded read, seek before its start and keep timestamps relative to
    the original file. Preroll frames are decoded for codec state only.
    A checkpoint seek failure lets a later retry rebuild the schedule.
    """
    tb = float(stream.time_base) if stream.time_base else 0.0
    origin = stream.start_time or 0
    seek_start = max(resume_start or 0, media_range[0] if media_range else 0)
    seeking = seek_start > 0
    if seeking:
        if not tb:
            raise RuntimeError("Recording has no time base for checkpoint seeking.")
        container.seek(int(max(0, seek_start - 1.0) / tb) + origin,
                       stream=stream, backward=True, any_frame=False)
    step = 1.0 / fps
    last = None
    fallback = 0.0
    safe = bool(tb)

    def frames():
        for packet in container.demux(stream):
            if stop.is_set():
                return
            if packet.dts is not None or packet.pts is not None:
                yield from decode_packet(packet)
        if not stop.is_set():
            flush = getattr(decoder, "Flush", None)
            if flush is not None:
                yield from flush()
            elif flush_packet is not None:
                # Older PyNvDecoder builds drain reordered frames when Decode
                # receives an empty PacketData (the NVDEC end-of-stream packet).
                yield from decoder.Decode(flush_packet)
            else:
                raise RuntimeError("Decoder has no Flush method or end-of-stream packet.")

    for frame in frames():
        if stop.is_set():
            return
        raw = frame.getPTS() if hasattr(frame, "getPTS") else None
        media = (raw - origin) * tb if raw is not None and tb else None
        valid = media is not None and math.isfinite(media) and media >= 0 and (last is None or media > last)
        if (require_timestamps or media_range) and not valid:
            raise RuntimeError("Recording media timestamps are unreliable; refusing to invent recorded times.")
        if media_range and media >= media_range[1]:
            return
        if recording_duration is not None and valid and media >= recording_duration:
            raise RuntimeError("Recording frame exceeds the declared video duration; refusing to truncate recorded timestamps.")
        if seeking and (not valid or (last is None and media > seek_start)):
            raise RuntimeError("Checkpoint seek cannot reproduce the original timestamps; retry from the beginning.")
        if not valid:
            safe = False
        if not safe:
            media = fallback
        last = media
        fallback = media + step
        if media_range and media < media_range[0]:
            continue
        yield frame, media, safe
