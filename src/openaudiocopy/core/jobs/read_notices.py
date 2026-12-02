"""Notices about the disc that a job reports besides the audio it read."""

from openaudiocopy.core.analysis.disc_turns import SkippedTurns, skipped_turns
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SAMPLE_RATE

from .model import TrackResult

_TURN_COUNTS = {1: "one turn", 2: "two turns", 3: "three turns"}


def skipped_turn_notices(
    tracks: tuple[TrackResult, ...], layout: DiscLayout
) -> tuple[str, ...]:
    """Describe each track where the drive kept jumping between turns of the disc."""
    starts = {track.number: track.start * FRAMES_PER_SECTOR for track in layout.tracks}
    notices = []

    for track in tracks:
        blocks = [
            block for read in track.passes for block in skipped_turns(read.recovery)
        ]
        if blocks:
            description = _description(blocks, starts[track.number])
            notices.append(f"Track {track.number:02d}: {description}")

    return tuple(notices)


def assumed_gap_notices(
    layout: DiscLayout, track_numbers: tuple[int, ...]
) -> tuple[str, ...]:
    """Name each extracted track whose gap was assumed, not detected."""
    notices = []
    for track in layout.tracks:
        if not track.gap_assumed or track.number not in track_numbers:
            continue
        if track.pregap_start < track.start:
            notices.append(
                f"Track {track.number:02d}: gap detection could not determine "
                "its higher indices. It was extracted as having none."
            )
        else:
            notices.append(
                f"Track {track.number:02d}: gap detection could not determine "
                "its gap or higher indices. It was extracted as having none."
            )
    return tuple(notices)


def _description(blocks: list[SkippedTurns], track_start: int) -> str:
    reads = sum(block.reads for block in blocks)
    farthest = max(abs(turns) for block in blocks for turns in block.turns)
    distance = _TURN_COUNTS[farthest]
    if farthest > 1:
        distance = f"up to {distance}"

    first = min(block.source.start for block in blocks)
    last = max(block.source.end for block in blocks) - 1
    position = f"at {_track_time(first - track_start)}"
    if _track_time(last - track_start) != _track_time(first - track_start):
        position = (
            f"between {_track_time(first - track_start)} "
            f"and {_track_time(last - track_start)}"
        )

    return (
        f"{reads} reads {position} returned audio from {distance} of the disc "
        "away. The drive keeps jumping across the disc's spiral there, which "
        "points to a scratch or dirt on the disc at that spot. Cleaning the disc "
        "or another drive may read it better."
    )


def _track_time(frames: int) -> str:
    # A block can begin in the pregap before its track.
    seconds = max(0, frames) // SAMPLE_RATE
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"
