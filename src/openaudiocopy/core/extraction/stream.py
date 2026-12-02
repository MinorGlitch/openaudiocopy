"""Route one corrected stream to output audio and verification ranges."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadSession
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.pcm.accuraterip import AccurateRipChecksums, AccurateRipDigest
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.core.planning.plan import ExtractionPlan, PlannedTrack
from openaudiocopy.core.verification.accuraterip.pressings import PressingChecksums

from .block_digests import BlockDigests
from .samples import PcmBlock, read_samples
from .verification_context import AlignedContext, read_verification_context


@dataclass(frozen=True, slots=True)
class ExtractedAudio:
    output: PcmDigest
    accuraterip: AccurateRipDigest | None
    missing_output: tuple[SampleRange, ...]
    omitted_output: tuple[SampleRange, ...] = ()


class PcmSink(Protocol):
    def write(self, pcm: bytes) -> int: ...

    def skip(self, frames: int) -> None:
        """Leave out unavailable frames; later audio keeps its planned file."""
        ...


def _extend(ranges: list[SampleRange], start: int, end: int) -> None:
    if ranges and ranges[-1].end == start:
        ranges[-1] = SampleRange(ranges[-1].start, SampleFramePosition(end))
    else:
        ranges.append(SampleRange(SampleFramePosition(start), SampleFramePosition(end)))


def read_track_audio(
    session: ReadSession,
    plan: ExtractionPlan,
    track: PlannedTrack,
    target: PcmSink,
    cancel: CancellationToken,
    progress: Callable[[SampleFrameCount], None],
    accuraterip: AccurateRipChecksums | None,
    verification_observer: Callable[[int, bytes, bool], None] | None = None,
    source_observer: Callable[[PcmBlock], None] | None = None,
    timing: Callable[[SampleRange, float], None] | None = None,
    *,
    available: SampleRange | None = None,
    read_limit: SectorCount | None = None,
    pressings: PressingChecksums | None = None,
    context_session: ReadSession | None = None,
    align_context: bool = False,
    block_digests: BlockDigests | None = None,
) -> ExtractedAudio:
    """Read a track's required audio and route it to output and checksums.

    With `align_context`, the reads were aligned on a drive without accurate
    stream, and the pressing-offset context is aligned to the delivered audio.
    `block_digests` receives the output audio that was read, at its source
    frames.
    """
    checksums = PcmChecksums()
    missing_ranges: list[SampleRange] = []
    omitted_ranges: list[SampleRange] = []
    received = 0
    block_size = SectorCount(
        min(plan.settings.read_sectors, plan.drive.max_read_sectors)
    )
    if read_limit is not None:
        if read_limit < 1:
            raise ValueError("Read limit must be positive")
        # The secure reader can collect several native packets per delivery.
        # Its command limit remains separate from this logical output group.
        block_size = read_limit
    required = plan.read_range(track)
    readable = track.audio.available if available is None else available

    def context(first: int, last: int) -> None:
        if first >= last:
            return
        read_verification_context(
            context_session,
            pressings,
            SampleRange(SampleFramePosition(first), SampleFramePosition(last)),
            readable,
            plan.layout.media_id,
            block_size,
            plan.settings.read_offset_frames,
            cancel,
        )

    aligned: AlignedContext | None = None
    if pressings is not None and align_context:
        aligned = AlignedContext(
            context_session,
            pressings,
            required,
            readable,
            plan.layout.media_id,
            plan.drive.max_read_sectors,
            plan.settings.read_offset_frames,
            cancel,
        )
        aligned.read_before()
    elif pressings is not None:
        context(pressings.extent.start, required.start)

    started = time.monotonic()
    try:
        for block in read_samples(
            session,
            required,
            readable,
            plan.layout.media_id,
            block_size,
            cancel,
            correction=plan.settings.read_offset_frames,
            # Missing verification-only context is reported as incomplete verification.
            # The output's own missing-sample policy is enforced below.
            missing=MissingSamples.PAD_SILENCE,
        ):
            if aligned is not None:
                aligned.update(block)
            elif pressings is not None:
                pressings.update(block.start, block.pcm, observed=block.observed)
            if source_observer is not None:
                source_observer(block)
            verification_block = block.within(track.audio.verification)
            if verification_block is not None:
                if accuraterip is not None:
                    accuraterip.update(
                        verification_block.pcm, observed=verification_block.observed
                    )
                if verification_observer is not None:
                    verification_observer(
                        verification_block.start,
                        verification_block.pcm,
                        verification_block.observed,
                    )

            selected = block.within(track.audio.output)

            omit = plan.effective_missing_samples == MissingSamples.OMIT
            if selected is not None and not selected.observed and omit:
                end = selected.start + selected.frames
                _extend(omitted_ranges, selected.start, end)
                target.skip(selected.frames)
            elif selected is not None:
                if not selected.observed:
                    end = selected.start + selected.frames
                    _extend(missing_ranges, selected.start, end)

                if target.write(selected.pcm) != len(selected.pcm):
                    raise OSError("Short PCM spool write")

                checksums.update(selected.pcm)
                if block_digests is not None and selected.observed:
                    block_digests.update(
                        SampleFramePosition(
                            selected.start + plan.settings.read_offset_frames
                        ),
                        selected.pcm,
                    )

            received += block.frames
            progress(SampleFrameCount(received))
            finished = time.monotonic()
            if timing is not None:
                timing(
                    SampleRange(
                        block.start, SampleFramePosition(block.start + block.frames)
                    ),
                    finished - started,
                )
            started = time.monotonic()
    except BaseException:
        # A failed/cancelled read may never yield a block. Its elapsed reading
        # time still belongs to the requested track and any later retry.
        if timing is not None:
            timing(plan.read_range(track), time.monotonic() - started)
        raise

    if aligned is not None:
        aligned.read_after()
    elif pressings is not None:
        context(required.end, pressings.extent.end)

    return ExtractedAudio(
        checksums.digest(),
        accuraterip.digest() if accuraterip is not None else None,
        tuple(missing_ranges),
        tuple(omitted_ranges),
    )
