"""Resolve CUE controls and embedded correction records on one audio timeline."""

from collections.abc import Mapping
from dataclasses import replace

from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion, merge_regions
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.tags import overlay_tags
from openaudiocopy.core.pcm.emphasis_tags import (
    EMPHASIS_FIELDS,
    regions_from_tags,
    with_emphasis,
)

from .model import CueDocument, Track
from .planning import SplitLayout


def cue_emphasis(
    document: CueDocument,
    sizes: Mapping[str, int],
    metadata: Mapping[str, AudioTags],
) -> tuple[CueDocument, tuple[EmphasisRegion, ...]]:
    offsets = {}
    end = 0
    sources = []
    for name in document.files:
        offsets[name] = end
        tags = metadata.get(name, AudioTags())
        if any(key.upper() in EMPHASIS_FIELDS for key, _ in tags.values):
            sources.extend(
                replace(region, start=region.start + end, end=region.end + end)
                for region in regions_from_tags(tags, sizes[name])
            )
        end += sizes[name]
    starts = [
        offsets[t.indices[0].filename] + t.indices[0].frame for t in document.tracks
    ]
    starts[0] = 0
    regions = []
    tracks = []
    for ordinal, track in enumerate(document.tracks):
        start = starts[ordinal]
        stop = starts[ordinal + 1] if ordinal + 1 < len(starts) else end
        declarations = overlay_tags(document.tags, track.tags)
        explicit = any(key.upper() in EMPHASIS_FIELDS for key, _ in declarations)
        if explicit:
            cue = regions_from_tags(AudioTags(declarations), stop - start)[0].status
            if "PRE" in track.flags and cue in (Emphasis.ABSENT, Emphasis.CORRECTED):
                cue = Emphasis.CONFLICT
        else:
            cue = Emphasis.PRESENT if "PRE" in track.flags else Emphasis.ABSENT
        points = sorted(
            {
                start,
                stop,
                *(
                    max(start, s.start)
                    for s in sources
                    if s.start < stop and s.end > start
                ),
                *(
                    min(stop, s.end)
                    for s in sources
                    if s.start < stop and s.end > start
                ),
            }
        )
        states = set()
        for first, last in zip(points, points[1:], strict=False):
            source = next(
                (s for s in sources if s.start <= first and last <= s.end), None
            )
            status = cue
            if source is not None and (
                source.status != Emphasis.UNKNOWN
                or not explicit
                and "PRE" not in track.flags
            ):
                # A completed correction in the source must never be applied
                # again because an older companion CUE still carries FLAGS PRE.
                # An explicitly unresolved source is not an ordinary track
                # merely because its companion CUE has no FLAGS PRE line.
                status = source.status
                if (
                    explicit
                    and status != cue
                    or (
                        status != Emphasis.CORRECTED
                        and "PRE" in track.flags
                        and status == Emphasis.ABSENT
                    )
                ):
                    status = Emphasis.CONFLICT
            states.add(status)
            regions.append(EmphasisRegion(first, last, status))
        if len(states) == 1:
            track = _track_with_emphasis(track, next(iter(states)))
        tracks.append(track)
    return replace(document, tracks=tuple(tracks)), merge_regions(tuple(regions))


def _track_with_emphasis(track: Track, state: Emphasis) -> Track:
    return replace(
        track,
        flags=tuple(flag for flag in track.flags if flag != "PRE")
        + (("PRE",) if state == Emphasis.PRESENT else ()),
        tags=with_emphasis(
            AudioTags(track.tags), (EmphasisRegion(0, 1, state),)
        ).values,
    )


def cue_emphasis_for_output(
    document: CueDocument,
    layout: SplitLayout,
    regions: tuple[EmphasisRegion, ...],
) -> tuple[CueDocument, bool]:
    """Describe retained track audio; mixed states require embedded intervals."""
    offsets = {source.filename: source.timeline.start for source in layout.sources}
    starts = [
        offsets[t.indices[0].filename] + t.indices[0].frame for t in document.tracks
    ]
    starts[0] = 0
    total = layout.sources[-1].timeline.end
    retained = tuple(span.source for file in layout.output.files for span in file.spans)
    tracks = []
    requires_tags = False

    for ordinal, track in enumerate(document.tracks):
        start = starts[ordinal]
        end = starts[ordinal + 1] if ordinal + 1 < len(starts) else total
        selections = tuple(
            (max(start, span.start), min(end, span.end))
            for span in retained
            if span.start < end and span.end > start
        )
        states = {
            region.status
            for region in regions
            if any(
                max(left, region.start) < min(right, region.end)
                for left, right in selections
            )
        }
        if len(states) > 1:
            requires_tags = True
        elif states:
            track = _track_with_emphasis(track, next(iter(states)))
        tracks.append(track)

    return replace(document, tracks=tuple(tracks)), requires_tags
