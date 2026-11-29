"""Deliver corrected, addressed PCM while retaining missing-sample positions."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadSession
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    FRAMES_PER_SECTOR,
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
    sector_position,
)

from .sequential import read_sectors

ZERO_CORRECTION = SampleFrameOffset(0)


@dataclass(frozen=True, slots=True)
class PcmBlock:
    start: SampleFramePosition
    pcm: bytes
    observed: bool

    @property
    def frames(self) -> SampleFrameCount:
        return SampleFrameCount(len(self.pcm) // FRAME_BYTES)

    def within(self, extent: SampleRange) -> PcmBlock | None:
        first = max(self.start, extent.start)
        last = min(self.start + self.frames, extent.end)
        if first >= last:
            return None

        return PcmBlock(
            SampleFramePosition(first),
            self.pcm[
                (first - self.start) * FRAME_BYTES : (last - self.start) * FRAME_BYTES
            ],
            self.observed,
        )


def _silence(
    start: SampleFramePosition,
    frames: int,
    block_frames: int,
    cancel: CancellationToken,
) -> Iterator[PcmBlock]:
    while frames:
        cancel.check()
        count = min(frames, block_frames)
        yield PcmBlock(start, bytes(count * FRAME_BYTES), observed=False)
        start = SampleFramePosition(start + count)
        frames -= count


def read_samples(
    session: ReadSession,
    requested: SampleRange,
    available: SampleRange,
    media_id: str,
    block_sectors: SectorCount,
    cancel: CancellationToken,
    *,
    correction: SampleFrameOffset = ZERO_CORRECTION,
    missing: MissingSamples = MissingSamples.ERROR,
    prepared_frames: Callable[[SampleRange, CancellationToken], bytes] | None = None,
) -> Iterator[PcmBlock]:
    """Positive correction reads later source frames for the same output position.

    `available` is a contiguous audio region bounded by the disc, data tracks or
    layout holes. It has sector-aligned edges. Unreadable boundary samples may
    be explicitly padded; ordinary read failures are always propagated.
    """
    if block_sectors <= 0:
        raise ValueError("Read block size must be positive")

    if type(correction) is not int or not isinstance(missing, MissingSamples):
        raise ValueError("Invalid sample correction or missing-sample policy")

    if available.start % FRAMES_PER_SECTOR or available.end % FRAMES_PER_SECTOR:
        raise ValueError("Available audio must have sector-aligned boundaries")

    if not available.frames:
        raise ValueError("Available audio must not be empty")

    cancel.check()

    if not requested.frames:
        return

    source = requested.shifted(correction)
    prefix = max(0, min(source.end, available.start) - source.start)
    suffix = max(0, source.end - max(source.start, available.end))
    if (prefix or suffix) and missing == MissingSamples.ERROR:
        raise DeviceError(
            DeviceErrorCode.OUT_OF_RANGE,
            f"Offset correction needs {prefix + suffix} "
            "unavailable stereo sample frames",
        )

    block_frames = block_sectors * FRAMES_PER_SECTOR
    yield from _silence(requested.start, prefix, block_frames, cancel)
    first, last = max(source.start, available.start), min(source.end, available.end)

    if prepared_frames is not None:
        for position in range(first, last, block_frames):
            cancel.check()
            span = SampleRange(
                SampleFramePosition(position),
                SampleFramePosition(min(last, position + block_frames)),
            )
            pcm = prepared_frames(span, cancel)
            cancel.check()
            if session.layout.media_id != media_id:
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "Read belongs to different media"
                )
            if len(pcm) != span.frames * FRAME_BYTES:
                raise ValueError("Prepared PCM does not cover the requested frames")
            yield PcmBlock(
                SampleFramePosition(position - correction), pcm, observed=True
            )
    elif first < last:
        for block in read_sectors(
            session,
            SectorAddress(first // FRAMES_PER_SECTOR),
            SectorAddress((last + FRAMES_PER_SECTOR - 1) // FRAMES_PER_SECTOR),
            media_id,
            block_sectors,
            cancel,
        ):
            block_start = sector_position(block.start)
            take_start = max(first, block_start)
            take_end = min(last, block_start + len(block.pcm) // FRAME_BYTES)
            pcm = block.pcm[
                (take_start - block_start) * FRAME_BYTES : (take_end - block_start)
                * FRAME_BYTES
            ]
            yield PcmBlock(
                SampleFramePosition(take_start - correction), pcm, observed=True
            )

    yield from _silence(
        SampleFramePosition(requested.end - suffix), suffix, block_frames, cancel
    )
