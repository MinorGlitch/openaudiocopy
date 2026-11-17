"""Resolve user selections without changing TOC track identity or verification."""

from dataclasses import replace

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex, TrackKind
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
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
    # Resolve TOC ownership inside the known audio region. An unrelated later
    # pregap must not block a selected interval that is already safe to read.
    session = layout.session_for(track)
    position = layout.tracks.index(track)
    toc_end = (
        layout.tracks[position + 1].start
        if track.number < session.last_track
        else session.lead_out
    )
    available = next(
        (
            SampleRange(sector_position(start), sector_position(end))
            for start, end in layout.audio_regions()
            if start <= track.pregap_start < end and track.start <= end
        ),
        None,
    )
    if available is None:
        raise ValueError("Selected track does not have a determined audio extent")
    start = sector_position(track.start)
    if available.start == sector_position(track.pregap_start):
        start = available.start
    return TrackAudioRanges(
        output=SampleRange(start, min(sector_position(toc_end), available.end)),
        verification=SampleRange(
            sector_position(track.start), sector_position(toc_end)
        ),
        available=available,
    )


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
