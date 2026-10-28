"""Measure a complete file through the shared bounded decoder."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest

from .source import FileSource


def check_audio(
    source: FileSource,
    cancel: CancellationToken,
    progress: Callable[[int], None] = lambda _: None,
) -> PcmDigest:
    checksums = PcmChecksums()
    progress(0)

    def consume(block: bytes) -> None:
        checksums.update(block)
        progress(checksums.digest().frames)

    region = SampleRange(SampleFramePosition(0), SampleFramePosition(source.frames))
    source.stream((region,), cancel, consume)
    return checksums.digest()
