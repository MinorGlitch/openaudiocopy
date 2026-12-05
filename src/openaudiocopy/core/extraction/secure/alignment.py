"""Find where a command's audio lies on a drive without accurate stream.

Such a drive begins each command some stereo frames before or after the
position it was asked for. Audio whose position is already known shows how
far: it is looked for in the command's audio around the place where it should
lie. Where no audio is known yet, a position is taken from the mean of several
reads of the same sectors.

Both procedures follow Exact Audio Copy 1.8: its aligned read command for the
search, and its start of an extraction for the position.
"""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace

import numpy as np

from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    FRAMES_PER_SECTOR,
    SECTOR_BYTES,
    SampleRange,
    SectorAddress,
    SectorCount,
)

# Sectors a command reads before and after the audio it is to deliver, so that
# all of it is there when the command begins late or early.
GUARD_SECTORS = 2
# A command that does not hold dependable known audio exactly is issued this
# often before its nearest match is accepted, as Exact Audio Copy does.
ALIGNMENT_ATTEMPTS = 3

# Whole sectors by which known audio is looked for, in this order, after the
# place it should lie and before any single frame is tried.
SECTOR_STEPS = (-1, 1, -2, 2)
# Then it is looked for frame by frame, this far each way.
SEARCH_FRAMES = 570
# Found nowhere, its nearest match is taken from within this many frames.
NEAREST_FRAMES = 127

# Reads of the same sectors that settle a position where none is known.
POSITION_TRIALS = 16
# A trial read is compared with the first read this far each way.
TRIAL_FRAMES = 580
# Sectors of a trial read that are looked for in the first read.
PROBE_SECTORS = 2
# A read that takes a position reads this far beyond its audio: the audio the
# trials are compared by may begin in the sector after it, and a shifted read
# must still hold that audio.
POSITION_GUARD_SECTORS = GUARD_SECTORS + 1


@dataclass(frozen=True, slots=True)
class Alignment:
    """Where known audio was found in a command's audio."""

    # The byte at which it begins. Negative when the command began after it.
    offset: int
    # Stereo frames from the command's address to where its audio began.
    # Negative is earlier on the disc.
    shift_frames: int
    # Found byte for byte. Otherwise the offset is the nearest match only.
    exact: bool


@dataclass(frozen=True, slots=True)
class StartPosition:
    """The position taken for audio that no known audio precedes."""

    # Stereo frames from where the first read began to where each trial read
    # began. None for a trial that failed or whose audio was not found.
    trial_offsets: tuple[int | None, ...]
    # Their rounded mean: where the reads' first sector is taken to begin,
    # counted from where the first read began.
    offset_frames: int
    # The audio from that place on.
    pcm: bytes


def locate(read: bytes, known: bytes, expected: int) -> Alignment:
    """Find known audio in a command's audio, near the byte it should begin at."""
    for offset in _exact_candidates(expected):
        if _begins_at(read, known, offset):
            return Alignment(
                offset=offset,
                shift_frames=(expected - offset) // FRAME_BYTES,
                exact=True,
            )

    offset = _nearest_offset(read, known, expected)
    return Alignment(
        offset=offset,
        shift_frames=(expected - offset) // FRAME_BYTES,
        exact=False,
    )


def audio_from(read: bytes, begin: int, size: int, known: bytes) -> bytes | None:
    """Return a command's audio from one byte on, or None when it is not all there.

    A negative `begin` lies before the command's audio: the command began
    late. `known` is the audio known from that byte on, and supplies what the
    command did not read.
    """
    if begin >= 0:
        pcm = read[begin : begin + size]
    else:
        missing = -begin
        if missing > len(known):
            return None
        pcm = known[:missing] + read[: size - missing]

    if len(pcm) != size:
        return None
    return pcm


@dataclass(frozen=True, slots=True)
class KnownAudio:
    """Audio at a known position, by which a command's audio is aligned."""

    # The sector at which `pcm` begins.
    sector: SectorAddress
    pcm: bytes
    # The byte of `pcm` from which it is looked for. What lies before it only
    # restores the beginning of a command that began late.
    search_from: int = 0
    # Confirmed audio, or a position taken from trial reads. A command that
    # does not hold it exactly is worth repeating.
    dependable: bool = True

    @property
    def end(self) -> int:
        return self.sector + len(self.pcm) // SECTOR_BYTES


@dataclass(slots=True)
class AlignmentCounts:
    """What aligning a reader's commands found, for its ReadAlignment."""

    shifted_reads: int = 0
    minimum_shift_frames: int = 0
    maximum_shift_frames: int = 0
    unmatched_reads: int = 0
    incomplete_reads: int = 0

    def note(self, found: Alignment) -> None:
        if not found.exact:
            self.unmatched_reads += 1
        elif found.shift_frames:
            shifts = [found.shift_frames]
            if self.shifted_reads:
                shifts += [self.minimum_shift_frames, self.maximum_shift_frames]
            self.minimum_shift_frames = min(shifts)
            self.maximum_shift_frames = max(shifts)
            self.shifted_reads += 1


@dataclass(frozen=True, slots=True)
class AlignedRead:
    """A command's audio cut out at its address, or None when there was none."""

    read: ReadBlock | None
    # Its known audio was found byte for byte, not only at the nearest match.
    exact: bool


def command_window(
    available: SampleRange, first: SectorAddress, total: SectorCount, after: int
) -> tuple[SectorAddress, SectorCount]:
    """Return the sectors an aligned command reads around its audio.

    It reads GUARD_SECTORS before the audio and `after` sectors beyond it,
    as far as the readable audio allows.
    """
    lower = available.start // FRAMES_PER_SECTOR
    upper = available.end // FRAMES_PER_SECTOR
    begin = max(lower, first - GUARD_SECTORS)
    end = min(upper, first + total + after)
    return SectorAddress(begin), SectorCount(end - begin)


def read_aligned(
    issue: Callable[[SectorAddress, SectorCount], ReadBlock | None],
    available: SampleRange,
    first: SectorAddress,
    total: SectorCount,
    known: KnownAudio,
    counts: AlignmentCounts,
) -> AlignedRead:
    """Issue a command with guard sectors and cut out the audio at its address.

    `issue` makes one command and returns None when it failed. A command
    that does not hold dependable known audio exactly is issued again, up to
    ALIGNMENT_ATTEMPTS times in all, and the last one's audio is placed at
    its nearest match. A failed command, or one that began too far off to
    hold all its audio, gives no read.
    """
    # The known audio must be there even when the command begins early.
    after = max(GUARD_SECTORS, known.end + 1 - (first + total))
    window_first, window_total = command_window(available, first, total, after)
    attempts = ALIGNMENT_ATTEMPTS if known.dependable else 1

    placed = AlignedRead(read=None, exact=False)
    for _ in range(attempts):
        read = issue(window_first, window_total)
        if read is None:
            return AlignedRead(read=None, exact=False)

        expected = (known.sector - read.start) * SECTOR_BYTES + known.search_from
        found = locate(read.pcm, known.pcm[known.search_from :], expected)
        counts.note(found)

        begin = (first - read.start) * SECTOR_BYTES - found.shift_frames * FRAME_BYTES
        # A command that began late lacks its first frames. They are known.
        restored = known.pcm[(first - known.sector) * SECTOR_BYTES :]
        pcm = audio_from(read.pcm, begin, total * SECTOR_BYTES, restored)
        if pcm is None:
            counts.incomplete_reads += 1
            placed = AlignedRead(read=None, exact=found.exact)
            continue

        placed = AlignedRead(
            read=replace(read, start=first, pcm=pcm), exact=found.exact
        )
        if found.exact:
            break

    return placed


def holds_position(audio: bytes) -> bool:
    """Tell whether audio can show where a read lies.

    Silence, or any one value repeated, is found at every shift alike.
    """
    frames = np.frombuffer(audio, dtype="<u4")
    return bool(frames.size) and bool((frames != frames[0]).any())


def position_probe(read: bytes) -> slice | None:
    """Choose the audio of a first read by which trial reads are compared with it.

    It begins one sector after the sector in which the audio first changes, so
    that every trial holds changing audio there however it is shifted. None
    when the audio changes nowhere, or so late that a shifted read need not
    hold it: such audio needs no position.
    """
    frames = np.frombuffer(read, dtype="<u4")
    changed = np.flatnonzero(frames != frames[0])
    if not changed.size:
        return None

    first = int(changed[0]) // FRAMES_PER_SECTOR + 1
    # One sector stays free after it for a trial that began late.
    sectors = min(PROBE_SECTORS, len(read) // SECTOR_BYTES - 1 - first)
    if sectors < 1:
        return None
    return slice(first * SECTOR_BYTES, (first + sectors) * SECTOR_BYTES)


def start_position(
    first: bytes, trials: Sequence[bytes | None], probe: slice
) -> StartPosition:
    """Take a position from a first read and trial reads of the same sectors.

    A trial that was not found counts as beginning where the first read did.
    """
    offsets = tuple(
        None if trial is None else _trial_offset(first, trial, probe)
        for trial in trials
    )
    mean = _rounded_mean([offset or 0 for offset in offsets])

    if mean >= 0:
        pcm = first[mean * FRAME_BYTES :]
    else:
        # The position lies before the first read's audio. The trial that
        # began earliest holds it.
        earliest, trial = min(
            (offset, trial)
            for offset, trial in zip(offsets, trials, strict=True)
            if offset is not None and trial is not None
        )
        pcm = trial[(mean - earliest) * FRAME_BYTES :]

    return StartPosition(trial_offsets=offsets, offset_frames=mean, pcm=pcm)


def _exact_candidates(expected: int) -> Iterator[int]:
    """Yield the bytes at which known audio is looked for, in order."""
    yield expected

    for sectors in SECTOR_STEPS:
        offset = expected + sectors * SECTOR_BYTES
        if offset >= 0:
            yield offset

    for frames in range(1, SEARCH_FRAMES + 1):
        yield expected + frames * FRAME_BYTES
        yield expected - frames * FRAME_BYTES


def _begins_at(read: bytes, known: bytes, offset: int) -> bool:
    if offset >= 0:
        return read[offset : offset + len(known)] == known

    # The command began after the known audio. Only the rest of it can match.
    missing = -offset
    if missing >= len(known):
        return False
    return read[: len(known) - missing] == known[missing:]


def _nearest_offset(read: bytes, known: bytes, expected: int) -> int:
    """Return the byte near the expected one at which the fewest bytes differ."""
    best = expected
    fewest = len(known) + 1

    for frames in range(NEAREST_FRAMES + 1):
        for offset in (
            expected + frames * FRAME_BYTES,
            expected - frames * FRAME_BYTES,
        ):
            differing = _differing_bytes(read, known, offset)
            if differing is not None and differing < fewest:
                best = offset
                fewest = differing

    return best


def _differing_bytes(read: bytes, known: bytes, offset: int) -> int | None:
    """Count the bytes that differ, or return None when the read ends too soon."""
    missing = max(0, -offset)
    begin = max(0, offset)
    expected = known[missing:]
    found = read[begin : begin + len(expected)]
    if not expected or len(found) != len(expected):
        return None

    return int(
        np.count_nonzero(
            np.frombuffer(found, dtype=np.uint8)
            != np.frombuffer(expected, dtype=np.uint8)
        )
    )


def _trial_offset(first: bytes, trial: bytes, probe: slice) -> int | None:
    """Return how many frames after the first read a trial read began."""
    audio = trial[probe]
    if len(audio) != probe.stop - probe.start:
        return None

    for frames in range(TRIAL_FRAMES + 1):
        for offset in (frames, -frames):
            begin = probe.start + offset * FRAME_BYTES
            if begin >= 0 and first[begin : begin + len(audio)] == audio:
                return offset

    return None


def _rounded_mean(values: Sequence[int]) -> int:
    """Round the mean to the nearest whole number, halves away from zero."""
    total = sum(values)
    magnitude = (abs(total) + len(values) // 2) // len(values)
    if total < 0:
        return -magnitude
    return magnitude
