"""Discovery prerequisites for selected output and its corrected source audio."""

from dataclasses import dataclass

from openaudiocopy.core.layout.requirements import unresolved_audio_layout
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleRange,
    sector_position,
)

from .selection import planned_audio


@dataclass(frozen=True, slots=True)
class ExtractionLayoutRequirements:
    gap_policy: GapPolicy
    selected_tracks: tuple[int, ...] | None = None
    include_indices: bool = False
    correction: SampleFrameOffset = SampleFrameOffset(0)
    output_mode: OutputMode = OutputMode.TRACKS
    catalog: CatalogSettings | None = None

    def unresolved(self, layout: DiscLayout) -> tuple[int, ...]:
        required = unresolved_audio_layout(
            layout,
            include_indices=self.include_indices,
            gap_policy=None if self.include_indices else self.gap_policy,
            selected_tracks=self.selected_tracks,
        )
        # Output bounds depend on these measurements. Recompute the corrected
        # extent against the discovered layout before allowing continuation.
        if required or not self.correction:
            return required

        unresolved: set[int] = set()
        for track in layout.tracks:
            if track.kind != TrackKind.AUDIO or (
                self.selected_tracks is not None
                and track.number not in self.selected_tracks
            ):
                continue
            audio = planned_audio(
                layout,
                track,
                self.gap_policy,
                self.output_mode,
                selected=None,
                catalog=self.catalog,
            )
            unresolved.update(
                _offset_boundaries(
                    layout,
                    track,
                    audio.output.shifted(self.correction),
                    audio.available,
                )
            )
        return tuple(sorted(unresolved))


def _offset_boundaries(
    layout: DiscLayout,
    source: DiscTrack,
    requested: SampleRange,
    available: SampleRange,
) -> set[int]:
    """Find unknown edges that could extend this contiguous audio region.

    Known data boundaries, session holes and measured zero-length pregaps remain
    real read limits. Discovery never substitutes assumed audio for those limits.
    An assumed data boundary is such a limit too: nothing is read past it.
    """
    session = layout.session_for(source)
    members = tuple(
        track
        for track in layout.tracks
        if session.first_track <= track.number <= session.last_track
    )
    required: set[int] = set()
    for index, track in enumerate(members):
        if track.pregap_known or track.data_boundary_assumed:
            continue
        if track.kind == TrackKind.AUDIO:
            lower_bound = None
            if index:
                lower_bound = members[index - 1].start
            elif session.number > 1:
                lower_bound = layout.sessions[session.number - 2].lead_out
            if (
                sector_position(track.start) == available.start
                and requested.start < available.start
                and (
                    lower_bound is None or requested.end > sector_position(lower_bound)
                )
            ):
                required.add(track.number)
            if (
                index > 0
                and members[index - 1].kind == TrackKind.AUDIO
                and sector_position(members[index - 1].end) == available.end
                and sector_position(track.start) > available.end
                and requested.end > available.end
                and requested.start < sector_position(track.end)
            ):
                required.add(track.number)
            continue

        if index == 0 or members[index - 1].kind != TrackKind.AUDIO:
            continue
        preceding = members[index - 1]
        # audio_regions excludes the entire audio track before unknown data.
        # A positive correction may need that track even when it is unchecked.
        if not (
            requested.end > available.end
            and requested.start < sector_position(preceding.end)
            and available.end < sector_position(preceding.end)
        ):
            continue
        if sector_position(preceding.pregap_start) <= available.end:
            required.add(track.number)
        elif (
            not preceding.pregap_known
            and index >= 2
            and members[index - 2].kind == TrackKind.AUDIO
            and sector_position(members[index - 2].end) == available.end
        ):
            # An explicit hole also needs a measured audio pregap to bridge it.
            required.update((preceding.number, track.number))
    return required
