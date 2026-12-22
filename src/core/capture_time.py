"""When the footage was RECORDED, as distinct from when it was indexed.

`clip_vectors.wall_ts` is the machine's clock at the moment a window was
embedded. On a live camera that is the recording time to within a second. On a
file it is the time the decoder reached that window, which on this index means
seven days in September 2026 for footage shot in March 2018 -- and a file
decoded flat out compresses five minutes of footage into about a hundred
seconds of it.

The consequence is not academic. A date filter over ingested footage selects
INGEST BATCHES, so "show me the afternoon of the 13th" cannot be asked at all,
and a day timeline draws every clip of a five-minute file on top of each other.

The recording time was never lost; it was just never read. MEVA's file names
carry it:

    drops-123-r13.school.2018-03-13.15-50-00.15-55-00.school.G336.r13
                         ^^^^^^^^^^ ^^^^^^^^ ^^^^^^^^
                         date       start    end

and `clip_vectors.clip_start` is the offset into that file, measured 0.0 to
300.0 against the 300 seconds the name claims. So the recording time of a
window is the file's start plus its offset, and nothing else has to be
inferred.

WITHOUT A ZONE, deliberately. The name states a local wall clock and says
nothing about where that clock was, so the value is stored as a naive
`timestamp` and rendered exactly as written. Reading it as UTC would silently
shift every timestamp in the index by the viewer's offset -- 15:50 displayed
as 23:50 to a reader in UTC+8 -- which is worse than the problem being fixed,
because it would look right.

Streams whose names carry no time get `None` and keep `wall_ts` as their only
clock. That is correct for a live camera, where `wall_ts` IS the recording
time.
"""

from __future__ import annotations

import datetime as dt
import re

#: `.YYYY-MM-DD.HH-MM-SS.HH-MM-SS.` anywhere in the stream id.
#:
#: Anchored on the dots so it cannot match a camera name that happens to
#: contain digits, and it takes the FIRST occurrence -- the names put the
#: timestamp before the site and camera, and nothing after it has this shape.
_STAMP = re.compile(
    r"\.(\d{4})-(\d{2})-(\d{2})\.(\d{2})-(\d{2})-(\d{2})\.(\d{2})-(\d{2})-(\d{2})\."
)


def file_span(stream_id: str) -> tuple[dt.datetime, dt.datetime] | None:
    """`(start, end)` as naive local wall clock, or None when the name has none.

    The end is only used to sanity-check the span; the start is what dates a
    clip. A name whose end is before its start, or more than a day after it,
    is rejected rather than trusted -- those are the shapes a coincidental
    match would take.
    """
    m = _STAMP.search(stream_id)
    if not m:
        return None
    y, mo, d, h1, m1, s1, h2, m2, s2 = (int(g) for g in m.groups())
    try:
        start = dt.datetime(y, mo, d, h1, m1, s1)
        end = dt.datetime(y, mo, d, h2, m2, s2)
    except ValueError:
        # 25-00-00, 2018-02-30: the shape matched and the value is not a time.
        return None
    if end < start:
        # A file that crosses midnight: the name carries one date and the end
        # belongs to the next day. Measured on this index: none do, so this is
        # a guard rather than a feature, and a day is the longest it may run.
        end += dt.timedelta(days=1)
    if end - start > dt.timedelta(days=1):
        return None
    return start, end


def capture_ts(stream_id: str, clip_start: float | None) -> dt.datetime | None:
    """When one clip was recorded, or None when the stream name does not say.

    `clip_start` is seconds into the file. Offsets beyond the file's own span
    are clamped rather than refused: the decoder occasionally emits a final
    window a fraction past the nominal end, and dating that window a second
    late is a better answer than dating it not at all.
    """
    span = file_span(stream_id)
    if span is None or clip_start is None:
        return None
    start, end = span
    offset = max(0.0, float(clip_start))
    at = start + dt.timedelta(seconds=offset)
    return min(at, end) if at > end else at
