"""The wording of a gap that gap detection left undetermined.

The run's warnings and a CUE sheet's REM WARNING lines state this fact in the
same words, so that a report that gathers both says it once.
"""

from openaudiocopy.core.models.disc import DiscTrack


def assumed_gap_warning(track: DiscTrack) -> str:
    if track.pregap_start < track.start:
        return (
            f"Track {track.number:02d}: its higher indices could not be "
            "determined; it is treated as having none"
        )
    return (
        f"Track {track.number:02d}: its gap and higher indices could not be "
        "determined; it is treated as having none"
    )
