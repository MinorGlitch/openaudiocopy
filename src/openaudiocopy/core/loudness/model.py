"""Exact BS.1770 block measurements, independent of files and tag formats."""

import math
from dataclasses import dataclass, field
from enum import StrEnum

from openaudiocopy_kernels import integrated_loudness

TARGET_LUFS = -18.0
MAX_BLOCK_BYTES = 128 * 1024 * 1024


class GainMode(StrEnum):
    OFF = "off"
    TRACK = "track"
    ALBUM = "album"


@dataclass(frozen=True, slots=True)
class Loudness:
    frames: int
    peak: float
    energies: bytes = field(repr=False)
    _lufs: float | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.frames) is not int or self.frames < 0:
            raise ValueError("Invalid measured frame count")
        if not math.isfinite(self.peak) or not 0 <= self.peak <= 1:
            raise ValueError("Invalid PCM sample peak")
        if not isinstance(self.energies, bytes) or len(self.energies) % 8:
            raise ValueError("Invalid loudness block measurements")
        if len(self.energies) > MAX_BLOCK_BYTES:
            raise ValueError("Loudness measurements exceed the 128 MiB limit")
        value = integrated_loudness(self.energies)
        object.__setattr__(self, "_lufs", value if math.isfinite(value) else None)

    @property
    def lufs(self) -> float | None:
        return self._lufs

    @property
    def gain_db(self) -> float | None:
        return None if self._lufs is None else TARGET_LUFS - self._lufs


def album_loudness(tracks: tuple[Loudness, ...]) -> Loudness:
    if not tracks:
        raise ValueError("Choose at least one track for an album")
    if sum(len(track.energies) for track in tracks) > MAX_BLOCK_BYTES:
        raise ValueError("Album loudness measurements exceed the 128 MiB limit")
    return Loudness(
        frames=sum(track.frames for track in tracks),
        peak=max(track.peak for track in tracks),
        energies=b"".join(track.energies for track in tracks),
    )
