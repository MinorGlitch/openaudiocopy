"""CTDB addresses the contiguous audio program, independent of HTOA and data."""

import base64
import hashlib
from dataclasses import dataclass

from openaudiocopy.core.models.disc import DiscLayout, TrackKind

STRIDE_FRAMES = 5880
MAX_OFFSET = STRIDE_FRAMES - 1


@dataclass(frozen=True, slots=True)
class CTDBDisc:
    start_sector: int
    offsets: tuple[int, ...]
    sectors: int

    def __post_init__(self) -> None:
        if (
            type(self.start_sector) is not int
            or self.start_sector < 0
            or type(self.sectors) is not int
            or not isinstance(self.offsets, tuple)
            or any(type(value) is not int for value in self.offsets)
            or not 1 <= len(self.offsets) <= 99
            or self.offsets[0] != 0
            or tuple(sorted(set(self.offsets))) != self.offsets
            or not 0 < self.sectors <= 100 * 60 * 75
            or self.offsets[-1] >= self.sectors
        ):
            raise ValueError("Invalid CTDB audio geometry")

    @property
    def identifier(self) -> str:
        values = (*self.offsets[1:], self.sectors)
        text = "".join(f"{value:08X}" for value in values).ljust(800, "0")
        digest = hashlib.sha1(text.encode("ascii")).digest()
        return base64.b64encode(digest).decode().translate(str.maketrans("+/=", "._-"))

    @property
    def frames(self) -> int:
        return self.sectors * 588

    @property
    def window_end(self) -> int:
        return (self.frames // STRIDE_FRAMES - 1) * STRIDE_FRAMES


def disc_geometry(layout: DiscLayout) -> CTDBDisc:
    audio = tuple(track for track in layout.tracks if track.kind == TrackKind.AUDIO)
    if not audio:
        raise ValueError("CTDB needs an audio program")

    session = layout.session_for(audio[0])
    if any(layout.session_for(track) != session for track in audio):
        raise ValueError("CTDB verification of multiple audio sessions is unsupported")
    if any(
        track.kind == TrackKind.DATA
        and audio[0].number < track.number <= session.last_track
        for track in layout.tracks
    ):
        raise ValueError(
            "CTDB needs one contiguous audio program with its own lead-out"
        )

    first = audio[0].start
    result = CTDBDisc(
        start_sector=first,
        offsets=tuple(track.start - first for track in audio),
        sectors=session.lead_out - first,
    )
    if result.window_end <= STRIDE_FRAMES:
        raise ValueError("Audio program is too short for the CTDB checksum window")
    return result


def lookup_toc(layout: DiscLayout) -> str:
    """Write the disc's whole TOC the way CUETools sends it to the database.

    Every track is named by its absolute start, a data track is marked with
    '-', and the last value is the disc's lead-out. The audio-only geometry is
    not enough: entries are published under this form, so a CD-Extra,
    mixed-mode or hidden-track disc is only described correctly with its
    data tracks and its first track's real start.
    """
    if not any(track.kind == TrackKind.AUDIO for track in layout.tracks):
        raise ValueError("CTDB lookup requires audio tracks")
    if any(track.start < 0 for track in layout.tracks):
        raise ValueError("CTDB lookup requires nonnegative track starts")

    positions = [
        ("-" if track.kind == TrackKind.DATA else "") + str(track.start)
        for track in layout.tracks
    ]
    return ":".join((*positions, str(layout.lead_out)))


def response_geometry(toc: str) -> CTDBDisc:
    """Decode the published TOC convention, including the CD-Extra separation."""
    tokens = toc.split(":")
    if not 2 <= len(tokens) <= 100 or any(
        not token.removeprefix("-").isascii()
        or not token.removeprefix("-").isdigit()
        or len(token) > 8
        for token in tokens
    ):
        raise ValueError("Invalid CTDB response TOC")
    positions = tuple(int(token.removeprefix("-")) for token in tokens)
    if tuple(sorted(set(positions))) != positions or tokens[-1].startswith("-"):
        raise ValueError("Invalid CTDB response track order")

    indices = [i for i, token in enumerate(tokens[:-1]) if not token.startswith("-")]
    if not indices or indices != list(range(indices[0], indices[-1] + 1)):
        raise ValueError("Invalid CTDB response audio program")
    first, last = indices[0], indices[-1]
    end = positions[last + 1]
    if last + 1 < len(tokens) - 1:
        end -= 11400
    return CTDBDisc(
        start_sector=positions[first],
        offsets=tuple(positions[i] - positions[first] for i in indices),
        sectors=end - positions[first],
    )
