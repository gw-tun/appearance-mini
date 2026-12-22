"""Folding a result page down to distinct moments.

Clips are 2-second windows taken every second (`window_seconds: 2.0`,
`stride_seconds: 1.0`), so every clip shares half its footage with its
neighbour and a moment that matches well matches in all of its windows at
once. Measured 2026-10-05 over five queries at top 100: at a two-second gap
only **179 of 500 hits were distinct**, and the worst query's hundred held
twenty-eight moments. Two thirds of what an operator scrolls past is footage
they have already seen.

TWO RULES, and only one of them is a judgement. That split is the whole design
rather than a refinement of it, because the two deserve different defaults.

`fold_overlapping` is arithmetic. Two windows of one run whose intervals
intersect are *literally the same footage*; the rule follows from the ingest
settings and chooses no number, so it is on by default and needs no apology.

`fold_by_gap` is a judgement. "Within thirty seconds" merges separate arrivals
at a door into one row, and whether that is right depends on what is being
looked for. It is off unless an operator asks, and the number they chose is
carried in the URL where they can see it.

FOLDED, NEVER DROPPED. Each kept hit records what it stands for, so a group
expands in place. `config.yaml: novelty_threshold` is the other option --
discarding near-duplicate windows at ingest -- and it is deliberately off: a
window dropped there is gone, and its own comment says the saving and the
recall cost were never measured.
"""

from __future__ import annotations

from typing import Iterable, Sequence, TypeVar

_Hit = TypeVar("_Hit")


def _seconds(hit) -> float:
    """A hit's position on whichever clock it carries.

    The RECORDED one where the footage has it. On ingested footage the two
    clocks are eight years apart, and grouping on the ingest clock would group
    by decode order -- which is nearly, but not exactly, recording order.
    """
    at = getattr(hit, "recorded_at", None) or getattr(hit, "capture_ts", None) or getattr(hit, "wall_ts", None)
    return at.timestamp() if hasattr(at, "timestamp") else 0.0


def fold_overlapping(hits: Sequence[_Hit]) -> list[tuple[_Hit, list[_Hit]]]:
    """Group hits that are the same footage. Returns `(kept, folded_away)`.

    A hit folds into an earlier one when they are the same `(run, stream)` and
    their `[clip_start, clip_end)` intervals intersect.

    BOTH KEYS, and the stream one is not belt-and-braces. `clip_start` is
    seconds since that run opened THAT STREAM, and one ingest run covers many
    files: measured on this index, 259 streams share a single `run_id`, and
    463,599 clips hold only 19,322 distinct `(run_id, clip_start)` pairs.
    Keying on the run alone folded clips from different cameras together on
    the strength of a shared offset -- a fold that hides unrelated footage,
    which is strictly worse than not folding at all. `(run_id, stream_id,
    clip_start)` is unique across the whole index.

    DIRECT OVERLAP WITH THE REPRESENTATIVE, not with a growing span. Chaining
    would fold a continuous match into a single row by transitivity: windows at
    0-2, 1-3, 2-4 … each overlap the next, so a camera where every window
    matched would collapse to one hit per run, and the first and last of them
    share no footage at all. That is a judgement about what counts as one
    event, which is `fold_by_gap`'s job and not this one's. Here a window folds
    only into a row it genuinely overlaps.

    At `window=2.0, stride=1.0` that halves a contiguous run: the window at 0
    absorbs the one at 1, the window at 2 absorbs the one at 3, and so on.

    Hits are assumed to arrive in score order, which is what the ranking
    returns, so the representative of each group is its best-scoring member.
    """
    kept: list[tuple[_Hit, list[_Hit]]] = []
    for hit in hits:
        where = (getattr(hit, "run_id", None), getattr(hit, "stream_id", None))
        start = float(getattr(hit, "clip_start", 0.0) or 0.0)
        end = float(getattr(hit, "clip_end", 0.0) or 0.0)
        for rep, group in kept:
            if (getattr(rep, "run_id", None),
                    getattr(rep, "stream_id", None)) != where:
                continue
            r0 = float(getattr(rep, "clip_start", 0.0) or 0.0)
            r1 = float(getattr(rep, "clip_end", 0.0) or 0.0)
            if start < r1 and r0 < end:      # half-open: touching is not overlapping
                group.append(hit)
                break
        else:
            kept.append((hit, []))
    return kept


def fold_by_gap(hits: Sequence[_Hit], seconds: float) -> list[tuple[_Hit, list[_Hit]]]:
    """Group hits of one stream recorded within `seconds` of each other.

    A JUDGEMENT, and the caller supplies the number. Measured over the same
    five queries, 500 hits folded to 159 at four seconds, 130 at ten and 105 at
    thirty -- so the wider settings are merging things an operator may well
    consider separate, and the number has to stay visible to them.

    The key is (stream, time) and not stream alone: on a live camera every hit
    shares a stream_id, and folding by that would collapse the whole result to
    one row.

    CHAINED, unlike `fold_overlapping`: the group's extent grows as hits join
    it, so a continuous presence becomes one row. That is the point of asking
    for a gap at all -- a two-minute loiter is one event, and the alternative
    rule would return it as sixty.
    """
    kept: list[tuple[_Hit, list[_Hit]]] = []
    spans: list[tuple[str, float, float]] = []
    for hit in hits:
        stream = getattr(hit, "stream_id", None)
        at = _seconds(hit)
        for i, (s, lo, hi) in enumerate(spans):
            if s == stream and lo - seconds <= at <= hi + seconds:
                spans[i] = (s, min(lo, at), max(hi, at))
                kept[i][1].append(hit)
                break
        else:
            spans.append((stream, at, at))
            kept.append((hit, []))
    return kept


def dedup_hits(hits, seconds: float = 4.0):
    """Drop near-duplicate hits, keeping the best-scoring of each group.

    Consecutive windows of one clip overlap, so a top-k over a looping camera
    fills with the same moment over and over. Measured on this index: a top-10
    held four distinct clips, three of them repeated three times with
    byte-identical thumbnails, and every hit for one query scored an identical
    0.0122. Handing that to a reranker is ten judgements of four pictures.

    The key is (stream, time), not stream alone: on a live camera every hit
    shares a stream_id and deduping by it would collapse the whole result to
    one row. Hits are assumed to arrive in score order, which is what the
    ranking query returns.

    Kept for the reranker, which drops rather than folds -- it is choosing what
    to spend VLM calls on, and a hit it never judges has no group to expand.
    New callers want `fold_by_gap`, which keeps what it folds.
    """
    kept, anchors = [], []
    for hit in hits:
        ts = hit.wall_ts.timestamp() if hasattr(hit.wall_ts, "timestamp") else 0.0
        if any(s == hit.stream_id and abs(ts - t) < seconds for s, t in anchors):
            continue
        anchors.append((hit.stream_id, ts))
        kept.append(hit)
    return kept


def apply(hits: Sequence[_Hit], *, overlapping: bool, gap: float | None,
          protect: Iterable[int] = ()) -> list[tuple[_Hit, list[_Hit]]]:
    """Both rules, in order, with the focused clip protected.

    `protect` holds clip ids that must come back as a group's REPRESENTATIVE
    rather than inside one. The focused clip is the case: `focus` promises the
    window on screen contains the clip it was opened for, and a fold that hid
    it would end that guarantee silently -- which is the failure `focus_miss`
    was added to make audible.

    Promotion rather than exemption, so the group is not also returned
    separately: the protected hit swaps places with its representative and the
    group stays intact around it.
    """
    groups = fold_overlapping(hits) if overlapping else [(h, []) for h in hits]
    if gap:
        # The second rule runs over the survivors, so a gap fold never has to
        # re-discover what the overlap fold already grouped.
        reps = [rep for rep, _ in groups]
        by_rep = {id(rep): members for rep, members in groups}
        groups = [
            (rep, [*by_rep.get(id(rep), []),
                   *(m for inner in members for m in (by_rep.get(id(inner), []) + [inner]))])
            for rep, members in fold_by_gap(reps, gap)
        ]

    wanted = set(protect)
    if not wanted:
        return groups
    out: list[tuple[_Hit, list[_Hit]]] = []
    for rep, members in groups:
        hit = next((m for m in members if getattr(m, "id", None) in wanted), None)
        if hit is None:
            out.append((rep, members))
            continue
        rest = [m for m in members if m is not hit]
        out.append((hit, [rep, *rest]))
    return out
