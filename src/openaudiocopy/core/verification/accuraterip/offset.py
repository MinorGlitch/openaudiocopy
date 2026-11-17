"""Offset-search CRC at track sector 450; positive correction reads later PCM.

The 588 little-endian stereo words have weights 1..588, modulo 2**32.
Rolling sums evaluate every candidate once, independently of record order.
This locates an offset; it does not verify the full track.
"""

import struct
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
    if not 0 <= radius <= SEARCH_RADIUS:
        raise ValueError("Offset-search radius is out of range")
    if len(pcm) != (WINDOW_FRAMES + 2 * radius) * 4:
        raise ValueError("Offset search needs the complete window and both margins")
    values = tuple(word for (word,) in struct.iter_unpack("<I", pcm))
    total = sum(values[:WINDOW_FRAMES])
    weighted = sum((i + 1) * value for i, value in enumerate(values[:WINDOW_FRAMES]))
    found = []
    for start in range(2 * radius + 1):
        if start % 128 == 0:
            cancel.check()
        crc = weighted & MASK
        if crc != 0 and crc in expected:
            found.append(start - radius)
        if start < 2 * radius:
            incoming = values[start + WINDOW_FRAMES]
            weighted += WINDOW_FRAMES * incoming - total
            total += incoming - values[start]
    cancel.check()
    return tuple(found)


@dataclass(frozen=True, slots=True)
class TrackOffsetCandidates:
    track: int
    candidates: tuple[int, ...]


def select_offset(tracks: tuple[TrackOffsetCandidates, ...]) -> int | None:
    """Six distinct tracks must each identify exactly the same single candidate.

    Empty or ambiguous candidates invalidate this disc's calibration. A drive
    lookup cannot break a tie or hide a contradictory pressing.
    """
    if len(tracks) < MIN_TRACKS or len({item.track for item in tracks}) != len(tracks):
        return None
    if any(len(item.candidates) != 1 for item in tracks):
        return None
    offsets = {item.candidates[0] for item in tracks}
    return next(iter(offsets)) if len(offsets) == 1 else None


@dataclass(frozen=True, slots=True)
class CalibrationResult:
    disc_id: str
    toc_hash: str
    source_sha256: str
    tracks: tuple[TrackOffsetCandidates, ...]

    @property
    def offset(self) -> int | None:
        return select_offset(self.tracks)
