"""Route one corrected stream to output audio and canonical verification windows."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadSession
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

from .samples import PcmBlock, read_samples


@dataclass(frozen=True, slots=True)
class ExtractedAudio:
    output: PcmDigest
    accuraterip: AccurateRipDigest | None
    missing_output: tuple[SampleRange, ...]


class PcmSink(Protocol):
    def write(self, pcm: bytes) -> int: ...


def read_track_audio(
    session: ReadSession,
    plan: ExtractionPlan,
    track: PlannedTrack,
    target: PcmSink,
    cancel: CancellationToken,
    progress: Callable[[SampleFrameCount], None],
    accuraterip: AccurateRipChecksums | None,
    canonical_observer: Callable[[int, bytes, bool], None] | None = None,
    source_observer: Callable[[PcmBlock], None] | None = None,
    timing: Callable[[SampleRange, float], None] | None = None,
) -> ExtractedAudio:
    checksums = PcmChecksums()
    missing_ranges: list[SampleRange] = []
    received = 0
    block_size = SectorCount(
        min(plan.settings.read_sectors, plan.drive.max_read_sectors)
    )

    started = time.monotonic()
    for block in read_samples(
        session,
        plan.read_range(track),
        track.audio.available,
        plan.layout.media_id,
        block_size,
        cancel,
        correction=plan.settings.read_offset_frames,
        # Missing verification-only context is reported as incomplete verification.
        # The output's own missing-sample policy is enforced below.
        missing=MissingSamples.PAD_SILENCE,
    ):
        if source_observer is not None:
            source_observer(block)
        canonical = block.within(track.audio.canonical)
        if canonical is not None:
            if accuraterip is not None:
                accuraterip.update(canonical.pcm, observed=canonical.observed)
            if canonical_observer is not None:
                canonical_observer(canonical.start, canonical.pcm, canonical.observed)

        selected = block.within(track.audio.output)

        if selected is not None:
            if not selected.observed:
                if plan.settings.missing_samples == MissingSamples.ERROR:
                    raise DeviceError(
                        DeviceErrorCode.OUT_OF_RANGE,
                        "Output needs unavailable stereo sample frames",
                    )

                end = SampleFramePosition(selected.start + selected.frames)

                if missing_ranges and missing_ranges[-1].end == selected.start:
                    missing_ranges[-1] = SampleRange(missing_ranges[-1].start, end)
                else:
                    missing_ranges.append(SampleRange(selected.start, end))

            if target.write(selected.pcm) != len(selected.pcm):
                raise OSError("Short PCM spool write")

            checksums.update(selected.pcm)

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

    return ExtractedAudio(
        checksums.digest(),
        accuraterip.digest() if accuraterip is not None else None,
        tuple(missing_ranges),
    )
