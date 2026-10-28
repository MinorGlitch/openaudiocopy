"""Bounded PCM-to-WAVE output and an independent reread of the payload."""

import os
import wave
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import (
    CHANNELS,
    FRAME_BYTES,
    SAMPLE_BYTES,
    SAMPLE_RATE,
    SampleFrameCount,
)
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest

BLOCK_FRAMES = 16_384
Progress = Callable[[SampleFrameCount], None]


class OutputIntegrityError(Exception):
    """Finalized WAVE format, size or PCM differs from the extracted stream."""


def write_wave(
    spool: Path,
    destination: Path,
    expected: PcmDigest,
    cancel: CancellationToken,
    progress: Progress,
) -> None:
    cancel.check()

    with spool.open("rb") as source, destination.open("xb") as target:
        with wave.open(target, "wb") as output:
            output.setnchannels(CHANNELS)
            output.setsampwidth(SAMPLE_BYTES)
            output.setframerate(SAMPLE_RATE)
            output.setnframes(expected.frames)
            count = 0

            while pcm := source.read(BLOCK_FRAMES * FRAME_BYTES):
                cancel.check()

                if len(pcm) % FRAME_BYTES:
                    raise OutputIntegrityError(
                        "Spool ends inside a stereo sample frame"
                    )

                output.writeframesraw(pcm)
                count += len(pcm) // FRAME_BYTES
                progress(SampleFrameCount(count))

            if count != expected.frames:
                raise OutputIntegrityError("Spool has an unexpected sample count")

        cancel.check()
        target.flush()
        os.fsync(target.fileno())


def check_wave(
    path: Path,
    expected: PcmDigest,
    cancel: CancellationToken,
    progress: Progress,
) -> None:
    if inspect_wave(path, expected.frames, cancel, progress) != expected:
        raise OutputIntegrityError("WAVE payload differs from the extracted PCM")


def inspect_wave(
    path: Path,
    frames: SampleFrameCount,
    cancel: CancellationToken,
    progress: Progress,
) -> PcmDigest:
    """Validate actual PCM length/format; a digest alone does not establish origin."""
    checksums = PcmChecksums()

    with wave.open(str(path), "rb") as source:
        if (
            source.getnchannels() != CHANNELS
            or source.getsampwidth() != SAMPLE_BYTES
            or source.getframerate() != SAMPLE_RATE
            or source.getnframes() != frames
            or source.getcomptype() != "NONE"
        ):
            raise OutputIntegrityError("WAVE header differs from the extraction format")

        while pcm := source.readframes(BLOCK_FRAMES):
            cancel.check()
            checksums.update(pcm)
            progress(checksums.digest().frames)

    cancel.check()

    result = checksums.digest()
    if result.frames != frames:
        raise OutputIntegrityError("WAVE payload length differs from its header")
    return result
