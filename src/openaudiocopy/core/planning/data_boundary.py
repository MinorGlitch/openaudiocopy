"""Say what was measured and what is assumed where audio ends before data."""

from openaudiocopy.core.models.disc import (
    DATA_CODED_PREGAP_SECTORS,
    DiscLayout,
    DiscTrack,
    audio_end_before_data,
)
from openaudiocopy.core.models.units import sector_position

from .track import PlannedTrack


def assumed_data_boundary(layout: DiscLayout, track: DiscTrack) -> DiscTrack | None:
    """The data track whose assumed boundary ends this audio track, if any."""
    data = layout.data_after(track)
    if data is None or not data.data_boundary_assumed:
        return None
    return data


def unmeasured_pregap_warning(track_number: int, data_number: int) -> str:
    """The warning that a data track's pregap after an audio track was not measured."""
    return (
        f"Track {track_number:02d}: the pregap of data track "
        f"{data_number:02d}, which follows it, could not be measured."
    )


def data_boundary_warnings(
    layout: DiscLayout, tracks: tuple[PlannedTrack, ...]
) -> tuple[str, ...]:
    """Warn about each planned track whose output ends at an assumed boundary.

    An excerpt or range that stops short of the boundary does not depend on
    the assumption.
    """
    warnings = []
    for planned in tracks:
        data = assumed_data_boundary(layout, planned.source)
        if data is None:
            continue
        end = audio_end_before_data(planned.source, data)
        if end is None or planned.audio.output.end < sector_position(end):
            continue
        warnings.extend(track_data_boundary_warnings(layout, planned.source))
    return tuple(warnings)


def track_data_boundary_warnings(
    layout: DiscLayout, track: DiscTrack
) -> tuple[str, ...]:
    """Warn when a track ends at an assumed boundary before a data track.

    The measured fact and the assumption made from it are separate warnings,
    so that a reader of the report can tell them apart.
    """
    data = assumed_data_boundary(layout, track)
    if data is None:
        return ()
    end = audio_end_before_data(track, data)
    if end is None:
        return ()

    return (
        unmeasured_pregap_warning(track.number, data.number),
        f"Track {track.number:02d}: assumed to end at sector {end - 1}, "
        f"{data.start - end} sectors before data track {data.number:02d}. "
        f"A data track's pregap ends with at least "
        f"{DATA_CODED_PREGAP_SECTORS} sectors recorded as data. The end of "
        "the track may hold pregap silence. If this disc's data pregap is "
        "longer, the end may hold noise or read errors; if it is shorter, "
        "up to two seconds of audio are missing.",
    )
