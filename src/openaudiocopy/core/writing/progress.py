"""What the CD Write window shows from a recorder's progress.

Recorders report how far they are as a count against a total, in their own
units: sectors from the session's start, sectors on the disc, or a percentage.
The share of the total, applied to the planned program area, gives the place
on the disc, the bytes written and the track being written.
"""

from collections import deque
from dataclasses import dataclass

from .devices import WriteProgress, WriteStage
from .model import WritePlan

SECTOR_BYTES = 2352
SECTORS_PER_SECOND = 75
# 1x in kB/s, as writing speeds are given.
SINGLE_SPEED_KBPS = SECTORS_PER_SECOND * SECTOR_BYTES / 1000
# A recorder this much slower than the selected speed chose its own.
SLOWER_THAN_SELECTED = 0.85
# Speed is measured over the last few seconds, so it settles between updates.
SPEED_WINDOW = 3.0


@dataclass(frozen=True, slots=True)
class WritePosition:
    # Sector on the disc, from the start of the program area of this session.
    sector: int
    written_bytes: int
    track: int | None
    # How much of that track is written, from 0 to 1.
    track_share: float | None


def write_position(plan: WritePlan, value: WriteProgress) -> WritePosition | None:
    if value.total <= 0:
        return None
    share = min(1.0, max(0.0, value.completed / value.total))
    program = plan.session.program
    written = round(share * (plan.lead_out - program))
    sector = program + written

    track = value.track
    planned = next((t for t in plan.tracks if t.number == track), None)
    if planned is None:
        planned = next((t for t in plan.tracks if t.start <= sector < t.end), None)
    if planned is None:
        return WritePosition(sector, written * SECTOR_BYTES, track, None)
    length = max(1, planned.end - planned.start)
    track_share = min(1.0, max(0.0, (sector - planned.start) / length))
    return WritePosition(sector, written * SECTOR_BYTES, planned.number, track_share)


class SpeedMeter:
    """The writing speed as a multiple of audio playback, as CD drives give it."""

    def __init__(self) -> None:
        self.samples: deque[tuple[float, int]] = deque()

    def add(self, seconds: float, sector: int) -> float | None:
        self.samples.append((seconds, sector))
        while len(self.samples) > 2 and seconds - self.samples[1][0] >= SPEED_WINDOW:
            self.samples.popleft()
        first_time, first_sector = self.samples[0]
        elapsed = seconds - first_time
        if elapsed < 0.5 or sector < first_sector:
            return None
        return (sector - first_sector) / elapsed / SECTORS_PER_SECOND


class AverageSpeed:
    """The recorder's speed over the whole write, from its progress.

    Measured between the first and last progress of the Writing stage, so the
    lead-in and the disc's finishing are left out.
    """

    def __init__(self, plan: WritePlan) -> None:
        self.plan = plan
        self.first: tuple[float, int] | None = None
        self.last: tuple[float, int] | None = None

    def add(self, seconds: float, value: WriteProgress) -> None:
        if value.stage != WriteStage.WRITING:
            return
        position = write_position(self.plan, value)
        if position is None:
            return
        if self.first is None:
            self.first = (seconds, position.sector)
        self.last = (seconds, position.sector)

    @property
    def speed(self) -> float | None:
        """A multiple of 1x; None over less than a second of writing."""
        if self.first is None or self.last is None:
            return None
        elapsed = self.last[0] - self.first[0]
        sectors = self.last[1] - self.first[1]
        if elapsed < 1 or sectors <= 0:
            return None
        return sectors / elapsed / SECTORS_PER_SECOND


def speed_note(selected_kbps: int, measured: float) -> str:
    """Say when the recorder wrote clearly slower than the speed selected.

    A recorder may accept a speed and still write some discs slower, choosing
    from its own table for that kind of disc.
    """
    if not selected_kbps:
        return ""
    selected = selected_kbps / SINGLE_SPEED_KBPS
    if measured >= selected * SLOWER_THAN_SELECTED:
        return ""
    return (
        f"The recorder wrote at about {measured:.0f}x; {selected:.0f}x was "
        "selected. It chose a slower speed for this disc."
    )
