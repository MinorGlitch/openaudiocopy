"""Offset-search CRC at track sector 450; positive correction reads later PCM.

The 588 little-endian stereo words have weights 1..588, modulo 2**32.
Rolling sums evaluate every candidate once, independently of record order.
This locates an offset; it does not verify the full track.
"""

import struct
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken

SEARCH_RADIUS = 1763
PROBE_SECTOR = 450
WINDOW_FRAMES = 588
MIN_TRACKS = 6
MASK = 0xFFFFFFFF


def candidates(
    pcm: bytes,
    expected: frozenset[int],
    cancel: CancellationToken,
    *,
    radius: int = SEARCH_RADIUS,
) -> tuple[int, ...]:
    """Every shift at which the window's CRC is one of `expected`."""
    return tuple(
        shift
        for shift, crc in _rolling(pcm, radius, cancel)
        if crc != 0 and crc in expected
    )


def track_candidates(
    pcm: bytes, expected: frozenset[int], cancel: CancellationToken
) -> tuple[int, ...]:
    """The shifts at which a track's window matches its AccurateRip records.

    Each pressing's record matches at its own shift, so a disc pressed more
    than once gives several. A window that repeats, such as a steady tone,
    matches one record at many shifts; such a track identifies nothing and
    gives none.
    """
    shifts: dict[int, list[int]] = {}
    for shift, crc in _rolling(pcm, SEARCH_RADIUS, cancel):
        if crc != 0 and crc in expected:
            shifts.setdefault(crc, []).append(shift)
    if any(len(found) > 1 for found in shifts.values()):
        return ()
    return tuple(sorted({found[0] for found in shifts.values()}))


def _rolling(
    pcm: bytes, radius: int, cancel: CancellationToken
) -> Iterator[tuple[int, int]]:
    """Yield the window's CRC at every shift from -radius to +radius."""
    if not 0 <= radius <= SEARCH_RADIUS:
        raise ValueError("Offset-search radius is out of range")
    if len(pcm) != (WINDOW_FRAMES + 2 * radius) * 4:
        raise ValueError("Offset search needs the complete window and both margins")
    values = tuple(word for (word,) in struct.iter_unpack("<I", pcm))
    total = sum(values[:WINDOW_FRAMES])
    weighted = sum((i + 1) * value for i, value in enumerate(values[:WINDOW_FRAMES]))
    for start in range(2 * radius + 1):
        if start % 128 == 0:
            cancel.check()
        yield start - radius, weighted & MASK
        if start < 2 * radius:
            incoming = values[start + WINDOW_FRAMES]
            weighted += WINDOW_FRAMES * incoming - total
            total += incoming - values[start]
    cancel.check()


@dataclass(frozen=True, slots=True)
class TrackOffsetCandidates:
    track: int
    candidates: tuple[int, ...]


def consistent_offsets(tracks: tuple[TrackOffsetCandidates, ...]) -> tuple[int, ...]:
    """The offsets at which at least six distinct tracks match.

    A disc pressed more than once matches at one offset per pressing; nothing
    on the disc shows which pressing it is. Which of them is the drive's own
    offset is settled by the published correction or by other discs.
    """
    if len({item.track for item in tracks}) != len(tracks):
        return ()
    counts = Counter(offset for item in tracks for offset in set(item.candidates))
    return tuple(
        sorted(offset for offset, seen in counts.items() if seen >= MIN_TRACKS)
    )


@dataclass(frozen=True, slots=True)
class CalibrationResult:
    disc_id: str
    toc_hash: str
    source_sha256: str
    tracks: tuple[TrackOffsetCandidates, ...]

    @property
    def offsets(self) -> tuple[int, ...]:
        return consistent_offsets(self.tracks)
