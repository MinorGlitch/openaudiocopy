"""Project physical control flags onto output audio, including appended pregaps."""

from openaudiocopy.core.models.disc import (
    DiscLayout,
    TrackKind,
    audio_end_before_data,
)
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion, merge_regions
from openaudiocopy.core.models.output import AudioFile


def disc_regions(layout: DiscLayout) -> tuple[EmphasisRegion, ...]:
    regions = []
    for index, track in enumerate(layout.tracks):
        if track.kind != TrackKind.AUDIO:
            continue
        end = track.end
        if index + 1 < len(layout.tracks):
            following = layout.tracks[index + 1]
            if layout.session_for(following) == layout.session_for(track):
                end = min(end, following.pregap_start)

        data = layout.data_after(track)
        boundary = audio_end_before_data(track, data) if data is not None else None
        if boundary is not None:
            end = min(end, boundary)

        start = track.pregap_start
        if start < end:
            regions.append(
                EmphasisRegion(start * 588, end * 588, track.emphasis.status)
            )
    return merge_regions(tuple(regions))


def output_regions(
    file: AudioFile, regions: tuple[EmphasisRegion, ...]
) -> tuple[EmphasisRegion, ...]:
    projected = []
    for span in file.spans:
        position = span.source.start
        for region in regions:
            low, high = max(position, region.start), min(span.source.end, region.end)
            if low >= high:
                continue
            if low > position:
                projected.append(
                    EmphasisRegion(
                        span.file_start + position - span.source.start,
                        span.file_start + low - span.source.start,
                        Emphasis.UNKNOWN,
                    )
                )
            projected.append(
                EmphasisRegion(
                    span.file_start + low - span.source.start,
                    span.file_start + high - span.source.start,
                    region.status,
                )
            )
            position = high
        if position < span.source.end:
            projected.append(
                EmphasisRegion(
                    span.file_start + position - span.source.start,
                    span.file_start + span.source.frames,
                    Emphasis.UNKNOWN,
                )
            )
    return merge_regions(tuple(projected))


def output_warnings(
    regions: tuple[EmphasisRegion, ...],
    *,
    corrected: bool,
    tags: bool,
    cue: bool,
) -> tuple[str, ...]:
    states = {r.status for r in regions}
    warnings = []
    if states & {Emphasis.UNKNOWN, Emphasis.CONFLICT}:
        warnings.append(
            "Pre-emphasis is unresolved; automatic playback correction "
            "is withheld for those samples."
        )
    if not corrected and Emphasis.PRESENT in states and not tags and not cue:
        warnings.append(
            "This output cannot retain pre-emphasis flags. Keep a CUE sheet "
            "or choose a tagged format for correct playback."
        )
    return tuple(warnings)
