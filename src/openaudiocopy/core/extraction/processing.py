"""File processing with separate raw-source, retained-source and rendered digests."""

from collections.abc import Callable
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.normalization import normalization_gain
from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.models.trimming import TrimResult
from openaudiocopy.core.models.units import FRAME_BYTES, SampleFrameCount
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.core.pcm.peak import PeakMeter
from openaudiocopy.core.pcm.processing import PcmProcessor, apply_gain
from openaudiocopy.core.pcm.trimming import SilenceBounds


class DigestSink(Protocol):
    def write(self, pcm: bytes) -> int: ...
    def digest(self) -> PcmDigest: ...


class ScratchAudio(Protocol):
    """Seekable temporary audio, including Windows' wrapped temporary files."""

    def write(self, data: bytes, /) -> int: ...
    def read(self, size: int = -1, /) -> bytes: ...
    def seek(self, offset: int, whence: int = 0, /) -> int: ...


class ProcessingSink:
    def __init__(
        self,
        file: AudioFile,
        target: DigestSink,
        cancel: CancellationToken,
        *,
        scratch: ScratchAudio | None = None,
    ) -> None:
        if file.processing.deferred != (scratch is not None):
            raise ValueError("Deferred PCM processing requires a temporary stream")
        self.file = file
        self.target = target
        self.cancel = cancel
        self.scratch = scratch
        self.input_frames = 0
        self.omitted_frames = 0
        self.processor = PcmProcessor(file.processing, file.frames, cancel)
        self.source_checksums = PcmChecksums() if file.processing.active else None
        self.source_peak = PeakMeter()
        self.output_peak = PeakMeter()
        self.bounds = SilenceBounds() if file.processing.trim_silence else None
        self.result: ProcessingResult | None = None

    def _write_output(self, pcm: bytes) -> None:
        if self.target.write(pcm) != len(pcm):
            raise OSError("Short processed PCM write")
        self.output_peak.update(pcm)

    def write(self, pcm: bytes) -> int:
        self.cancel.check()
        if self.result is not None:
            raise ValueError("PCM processing is already complete")
        frames, partial = divmod(len(pcm), FRAME_BYTES)
        if partial or self.planned_frames + frames > self.file.frames:
            raise ValueError("PCM does not fit the planned processing extent")
        if self.scratch is None:
            self._write_output(self.processor.process(pcm))
        elif self.scratch.write(pcm) != len(pcm):
            raise OSError("Short temporary PCM write")

        self.input_frames += frames
        self.source_peak.update(pcm)
        if self.source_checksums is not None:
            self.source_checksums.update(pcm)
        if self.bounds is not None:
            self.bounds.update(pcm)
        return len(pcm)

    @property
    def planned_frames(self) -> int:
        """Frames of the planned file that were delivered or left out."""
        return self.input_frames + self.omitted_frames

    def skip(self, frames: int) -> None:
        """Leave out unavailable audio; the file becomes that much shorter."""
        self.cancel.check()
        if self.result is not None:
            raise ValueError("PCM processing is already complete")
        if frames < 0 or self.planned_frames + frames > self.file.frames:
            raise ValueError("Omitted audio does not fit the planned file")
        if self.scratch is None:
            self.processor.omit(frames)
        self.omitted_frames += frames

    def digest(self) -> PcmDigest:
        return self.target.digest()

    def source_digest(self) -> PcmDigest:
        if self.source_checksums is None:
            return self.target.digest()
        return self.source_checksums.digest()

    def finish(
        self, progress: Callable[[SampleFrameCount], None] | None = None
    ) -> None:
        self.cancel.check()
        if self.result is not None:
            raise ValueError("PCM processing is already complete")
        if self.planned_frames != self.file.frames:
            raise ValueError(
                "PCM processing ended before the planned file was complete"
            )
        trim = (
            self.bounds.result()
            if self.bounds is not None
            else TrimResult(SampleFrameCount(self.input_frames))
        )
        gain = normalization_gain(
            self.file.processing.normalization, self.source_peak.peak
        )
        retained = self.source_digest()

        if self.scratch is None:
            self.processor.finish()
        else:
            retained = self._render(trim, progress)
        self.cancel.check()
        if self.digest().frames != trim.frames:
            raise ValueError("Rendered PCM differs from its measured extent")
        self.result = ProcessingResult(
            source_peak=self.source_peak.peak,
            output_peak=self.output_peak.peak,
            normalization=gain,
            trim=trim,
            retained_digest=retained,
        )

    def _render(
        self, trim: TrimResult, progress: Callable[[SampleFrameCount], None] | None
    ) -> PcmDigest:
        assert self.scratch is not None
        checksums = PcmChecksums()
        gain = normalization_gain(
            self.file.processing.normalization, self.source_peak.peak
        )
        processor = (
            PcmProcessor(self.file.processing, trim.frames, self.cancel)
            if trim.frames
            else None
        )
        self.scratch.seek(trim.leading_frames * FRAME_BYTES)
        remaining = trim.frames
        if progress is not None:
            progress(trim.leading_frames)
        while remaining:
            self.cancel.check()
            count = min(16384, remaining)
            pcm = self.scratch.read(count * FRAME_BYTES)
            if len(pcm) != count * FRAME_BYTES:
                raise ValueError("Temporary PCM ended before its measured extent")
            checksums.update(pcm)
            assert processor is not None
            self._write_output(apply_gain(processor.process(pcm), gain, self.cancel))
            remaining -= count
            if progress is not None:
                progress(
                    SampleFrameCount(trim.leading_frames + trim.frames - remaining)
                )
        if processor is not None:
            processor.finish()
        if progress is not None:
            progress(self.file.frames)
        return checksums.digest()
