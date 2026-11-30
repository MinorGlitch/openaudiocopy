"""Relate displaced reads to the turns of the disc's spiral.

Audio lies along one spiral that is read at constant linear velocity, so a
turn holds more audio the farther it is from the centre. A read displaced by
whole turns means the pickup crossed to a neighbouring turn at that spot. A
drive that merely positions its audio stream inaccurately strays by far less,
and by amounts unrelated to the turn.
"""

import math
import statistics
from dataclasses import dataclass

from openaudiocopy.core.models.recovery import RecoveryReport
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SAMPLE_RATE,
    SECTORS_PER_SECOND,
    SampleRange,
    SectorAddress,
)

# IEC 60908 allows 1.2 to 1.4 m/s and a pitch of 1.5 to 1.7 µm. Discs longer
# than 80 minutes go below both.
SLOWEST_METRES_PER_SECOND = 1.1
FASTEST_METRES_PER_SECOND = 1.4
NARROWEST_PITCH_METRES = 1.4e-6
WIDEST_PITCH_METRES = 1.7e-6

# The program area begins at a radius of at most 25 mm, with the two-second
# pregap that precedes sector 0.
INNERMOST_START_METRES = 0.0245
OUTERMOST_START_METRES = 0.025
FIRST_PREGAP_SECTORS = 150

# From four turns on, the possible lengths of neighbouring counts overlap.
MAX_TURNS = 3

# A knock on the drive, or a seek that settled wrongly, displaces a read or
# two. A defect does it again on every pass over the same stretch.
REPEATED_READS = 3

# Reads that skipped at one spot imply the same turn length. Where the drive
# picks the audio up again varies by a fraction of a sector.
TURN_LENGTH_TOLERANCE = 0.02


@dataclass(frozen=True, slots=True)
class SkippedTurns:
    """Rereads of one damaged stretch that agree on audio from whole turns away."""

    # From the first to the last block that had such a read.
    source: SampleRange
    reads: int
    # Each distinct distance in turns, nearest first; negative is earlier.
    turns: tuple[int, ...]


def turn_frames(sector: SectorAddress) -> tuple[int, int]:
    """Return the shortest and longest turn a disc can have at a sector."""
    seconds = max(0, sector + FIRST_PREGAP_SECTORS) / SECTORS_PER_SECOND

    shortest = _turn_seconds(
        seconds,
        velocity=FASTEST_METRES_PER_SECOND,
        pitch=NARROWEST_PITCH_METRES,
        start_radius=INNERMOST_START_METRES,
    )
    longest = _turn_seconds(
        seconds,
        velocity=SLOWEST_METRES_PER_SECOND,
        pitch=WIDEST_PITCH_METRES,
        start_radius=OUTERMOST_START_METRES,
    )

    return math.floor(shortest * SAMPLE_RATE), math.ceil(longest * SAMPLE_RATE)


def _turn_seconds(
    seconds: float, *, velocity: float, pitch: float, start_radius: float
) -> float:
    # The spiral played so far fills the ring between the start radius and here.
    ring = pitch * velocity * seconds / math.pi
    radius = math.sqrt(start_radius**2 + ring)
    return 2 * math.pi * radius / velocity


def whole_turns(displacement: int, sector: SectorAddress) -> int | None:
    """Return the turns a displacement spans, or None when it fits no count."""
    shortest, longest = turn_frames(sector)
    distance = abs(displacement)

    for turns in range(1, MAX_TURNS + 1):
        if turns * shortest <= distance <= turns * longest:
            return turns if displacement > 0 else -turns

    return None


def skipped_turns(report: RecoveryReport) -> tuple[SkippedTurns, ...]:
    """Pick out the damaged stretches that were repeatedly read from whole turns away.

    A stretch is a run of neighbouring blocks that had to be reread. A defect
    makes the pickup jump at one place on the disc, so the displaced reads it
    causes gather in such a stretch, often one or two to a block. A drive that
    settles in the wrong place after a seek leaves single ones, on audio that
    otherwise reads.
    """
    stretches = []

    for stretch in report.reread_ranges:
        spans = []
        for displaced in report.displaced_reads:
            source = displaced.source
            if source.start < stretch.start or source.end > stretch.end:
                continue
            sector = SectorAddress(source.start // FRAMES_PER_SECTOR)
            spans.extend(
                (abs(displacement) / abs(turns), turns, source)
                for displacement in displaced.displacements
                if (turns := whole_turns(displacement, sector)) is not None
            )
        if len(spans) < REPEATED_READS:
            continue

        typical = statistics.median(length for length, _, _ in spans)
        agreeing = [
            (turns, source)
            for length, turns, source in spans
            if abs(length - typical) <= typical * TURN_LENGTH_TOLERANCE
        ]
        if len(agreeing) < REPEATED_READS:
            continue

        distances = {turns for turns, _ in agreeing}
        nearest_first = sorted(distances, key=lambda turns: (abs(turns), turns))
        stretches.append(
            SkippedTurns(
                source=SampleRange(
                    min(source.start for _, source in agreeing),
                    max(source.end for _, source in agreeing),
                ),
                reads=len(agreeing),
                turns=tuple(nearest_first),
            )
        )

    return tuple(stretches)
