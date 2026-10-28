"""Independent synthetic PCM and a small read-only CUE parser for expectations."""

import shlex
import struct
from pathlib import Path

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive


def image_drive() -> VirtualDrive:
    layout = DiscLayout(
        "image-fixture",
        (
            DiscTrack(
                1,
                SectorAddress(3),
                SectorAddress(15),
                indices=(
                    TrackIndex(0, SectorAddress(0)),
                    TrackIndex(2, SectorAddress(8)),
                ),
            ),
            DiscTrack(
                2,
                SectorAddress(15),
                SectorAddress(28),
                indices=(
                    TrackIndex(0, SectorAddress(13)),
                    TrackIndex(2, SectorAddress(20)),
                ),
            ),
        ),
        SectorAddress(28),
    )
    pcm = b"".join(struct.pack("<I", position + 1) for position in range(28 * 588))
    return VirtualDrive(layout, MemoryPcm(pcm))


def parse_cue(text: str) -> list[tuple[int, int, str, int]]:
    """Interpret FILE state at each INDEX, including EAC's mid-track FILE change."""
    result = []
    filename = ""
    track = 0
    seen: set[tuple[int, int]] = set()
    for line in text.splitlines():
        parts = shlex.split(line)
        if not parts:
            continue
        if parts[0] == "FILE":
            assert len(parts) == 3 and parts[2] == "WAVE"
            filename = parts[1]
            assert Path(filename).name == filename
        elif parts[0] == "TRACK":
            assert len(parts) == 3 and parts[2] == "AUDIO"
            track = int(parts[1])
        elif parts[0] == "INDEX":
            assert filename and track
            number = int(parts[1])
            assert (track, number) not in seen
            seen.add((track, number))
            minute, second, frame = map(int, parts[2].split(":"))
            assert minute >= 0 and 0 <= second < 60 and 0 <= frame < 75
            result.append(
                (track, number, filename, (minute * 60 + second) * 75 + frame)
            )
    return result
