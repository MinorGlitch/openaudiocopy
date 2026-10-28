"""Resolve user selections without changing TOC track identity or verification."""

from dataclasses import replace

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex, TrackKind
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    sector_position,
)

from .audio import TrackAudioRanges, track_audio_ranges
from .catalog import catalog_range


def validate_range(layout: DiscLayout, selected: SampleRange) -> None:
    if not selected.frames:
        raise ValueError("Select a nonempty audio range")
    if not any(
        sector_position(start) <= selected.start
        and selected.end <= sector_position(end)
        for start, end in layout.audio_regions()
    ):
        raise ValueError("The range crosses data, an unknown gap or a session boundary")


def selected_track_numbers(
    layout: DiscLayout, selected: SampleRange
) -> tuple[int, ...]:
    validate_range(layout, selected)
    numbers = []
    for track in layout.tracks:
        if track.kind != TrackKind.AUDIO:
            continue
        session = layout.session_for(track)
        position = layout.tracks.index(track)
        toc_end = (
            layout.tracks[position + 1].start
            if track.number < session.last_track
            else session.lead_out
        )
        # Only resolve tracks intersecting the range; a different audio session
        # may still have undiscovered boundaries.
        if (
            sector_position(track.pregap_start) >= selected.end
            or sector_position(toc_end) <= selected.start
        ):
            continue
        audio = _range_audio(layout, track)
        if audio.output.start < selected.end and selected.start < audio.output.end:
            numbers.append(track.number)
    return tuple(numbers)


def _range_audio(layout: DiscLayout, track: DiscTrack) -> TrackAudioRanges:
    audio = track_audio_ranges(layout, track, GapPolicy.NEXT)
    # A continuous range follows TOC ownership, so a track's following pregap
    # contributes to its canonical checksum. Include initial hidden audio only
    # for the first track in a contiguous audio region.
    start = audio.canonical.start
    if audio.available.start == sector_position(track.pregap_start):
        start = audio.available.start
    end = min(audio.canonical.end, audio.available.end)
    return replace(audio, output=SampleRange(start, end))


def planned_audio(
    layout: DiscLayout,
    track: DiscTrack,
    gaps: GapPolicy,
    mode: OutputMode,
    selected: SampleRange | None,
    catalog: CatalogSettings | None = None,
) -> TrackAudioRanges:
    audio = (
        _range_audio(layout, track)
        if mode == OutputMode.RANGE
        else track_audio_ranges(layout, track, gaps)
    )
    if mode == OutputMode.CATALOG:
        if catalog is None:
            raise ValueError("Catalog extraction needs excerpt settings")
        return replace(audio, output=catalog_range(audio.output, catalog))
    if mode == OutputMode.INDICES and audio.output.start < 0:
        # EAC's range/index commands begin at LBA 0; drive offset correction
        # remains a separate sample-domain concern in the reader.
        audio = replace(
            audio, output=SampleRange(SampleFramePosition(0), audio.output.end)
        )
    if mode == OutputMode.RANGE:
        if selected is None:
            raise ValueError("Range extraction needs a selected interval")
        output = SampleRange(
            max(audio.output.start, selected.start), min(audio.output.end, selected.end)
        )
        if not output.frames:
            raise ValueError("Track does not intersect the selected range")
        return replace(audio, output=output)
    return audio


def index_ranges(
    track: DiscTrack, output: SampleRange
) -> tuple[tuple[int, SampleRange], ...]:
    if not track.pregap_known or not track.indices_complete:
        raise ValueError(
            f"Discover gaps and indices before copying track {track.number:02d}"
        )
    indices = {index.number: index for index in track.indices}
    indices.setdefault(1, TrackIndex(1, track.start))
    if output.start < sector_position(track.start):
        indices.setdefault(0, TrackIndex(0, track.pregap_start))
    points = sorted(indices.values(), key=lambda index: index.position)
    result = []
    for position, index in enumerate(points):
        start = max(output.start, sector_position(index.position))
        end = output.end
        if position + 1 < len(points):
            end = min(end, sector_position(points[position + 1].position))
        if start < end:
            result.append((index.number, SampleRange(start, end)))
    if sum(region.frames for _, region in result) != output.frames:
        raise ValueError("Indices do not cover the selected track audio")
    return tuple(result)
