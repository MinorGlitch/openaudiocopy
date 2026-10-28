"""Identify the unresolved boundaries needed for audio output and CUE sheets."""

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscLayout, TrackKind


def unresolved_audio_layout(
    layout: DiscLayout,
    *,
    include_indices: bool,
    gap_policy: GapPolicy | None = None,
    selected_tracks: tuple[int, ...] | None = None,
) -> tuple[int, ...]:
    """A following data pregap bounds audio only within the same session.

    A later data session's unknown lead-in cannot block audio-session output.
    Higher indices are needed for CUE sheets, not for ordinary gap ownership.
    PREVIOUS needs a data boundary even when ordinary audio gaps are optional.
    Omit gap_policy when the operation requires every audio pregap.
    Omit selected_tracks to inspect the whole disc. Otherwise only the selected
    audio tracks and neighbouring pregaps that bound their output are required.
    """
    selected = set(selected_tracks) if selected_tracks is not None else None
    unresolved = set()
    for index, track in enumerate(layout.tracks):
        if track.kind != TrackKind.AUDIO or (
            selected is not None and track.number not in selected
        ):
            continue
        needs_gap = not track.pregap_known and gap_policy in (None, GapPolicy.NEXT)
        if needs_gap or (include_indices and not track.indices_complete):
            unresolved.add(track.number)

        session = layout.session_for(track)
        if track.number < session.last_track:
            following = layout.tracks[index + 1]
            if not following.pregap_known and (
                gap_policy != GapPolicy.PREVIOUS or following.kind == TrackKind.DATA
            ):
                unresolved.add(following.number)

    return tuple(sorted(unresolved))
