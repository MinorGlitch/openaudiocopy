"""Streaming integrity hashes over every delivered PCM sample, including padding."""

import hashlib
import zlib
from dataclasses import dataclass

from openaudiocopy.core.models.units import FRAME_BYTES, SampleFrameCount


@dataclass(frozen=True, slots=True)
class PcmDigest:
    frames: SampleFrameCount
    crc32: str
    sha256: str


class PcmChecksums:
    def __init__(self) -> None:
        self._crc = 0
        self._sha = hashlib.sha256()
        self._frames = 0

    def update(self, pcm: bytes) -> None:
        if len(pcm) % FRAME_BYTES:
            raise ValueError("PCM blocks must contain whole stereo sample frames")

        self._crc = zlib.crc32(pcm, self._crc)
        self._sha.update(pcm)
        self._frames += len(pcm) // FRAME_BYTES

    def digest(self) -> PcmDigest:
        return PcmDigest(
            SampleFrameCount(self._frames), f"{self._crc:08X}", self._sha.hexdigest()
        )
