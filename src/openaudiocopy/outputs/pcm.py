"""Accumulate one file's digest while track streams append to its PCM spool."""

from typing import BinaryIO

from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest


class PcmSpool:
    def __init__(self, target: BinaryIO) -> None:
        self.target = target
        self.checksums = PcmChecksums()

    def write(self, pcm: bytes) -> int:
        written = self.target.write(pcm)
        if written != len(pcm):
            raise OSError("Short PCM spool write")
        self.checksums.update(pcm)
        return written

    def digest(self) -> PcmDigest:
        return self.checksums.digest()
