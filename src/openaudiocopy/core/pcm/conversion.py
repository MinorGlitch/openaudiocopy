"""Streaming conversion to CD PCM, with explicit format and quantization rules."""

from collections.abc import Callable

import numpy as np
import soxr
from numpy.typing import NDArray

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.pcm import CD_PCM, PcmFormat


def validate_import_format(pcm_format: PcmFormat) -> None:
    if pcm_format.channels not in (1, 2):
        raise ValueError("CD-quality import conversion supports mono and stereo audio")
    if pcm_format.bits_per_sample not in (8, 16, 24, 32):
        raise ValueError(
            "CD-quality import conversion supports 8-, 16-, 24- and 32-bit PCM"
        )
    if not 8000 <= pcm_format.sample_rate <= 384000:
        raise ValueError("CD-quality import conversion supports 8–384 kHz audio")


def converted_frames(frames: int, sample_rate: int) -> int:
    if frames < 0 or sample_rate <= 0:
        raise ValueError("Invalid source length or sample rate")
    # Match SoXR's nearest output-frame count without floating-point drift.
    return (frames * CD_PCM.sample_rate * 2 + sample_rate) // (sample_rate * 2)


def _samples(pcm: bytes, pcm_format: PcmFormat) -> NDArray[np.float64]:
    width = pcm_format.sample_bytes
    if len(pcm) % pcm_format.frame_bytes:
        raise ValueError("Conversion received a partial PCM frame")
    if width == 3:
        octets = np.frombuffer(pcm, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        values = octets[:, 0] | (octets[:, 1] << 8) | (octets[:, 2] << 16)
        integers = (values ^ 0x800000) - 0x800000
    else:
        integers = np.frombuffer(pcm, dtype=f"<i{width}")
    return integers.astype(np.float64).reshape(-1, pcm_format.channels) / (
        1 << (pcm_format.bits_per_sample - 1)
    )


class CdPcmConverter:
    def __init__(
        self,
        source_format: PcmFormat,
        source_frames: int,
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        validate_import_format(source_format)
        self.format = source_format
        self.source_frames = source_frames
        self.frames = converted_frames(source_frames, source_format.sample_rate)
        self.cancel, self.consume = cancel, consume
        self.received = self.written = self.clipped_samples = 0
        self._finished = False
        self._resampler = (
            soxr.ResampleStream(
                source_format.sample_rate,
                CD_PCM.sample_rate,
                source_format.channels,
                dtype="float64",
                quality="VHQ",
            )
            if source_format.sample_rate != CD_PCM.sample_rate
            else None
        )
        self._dither = source_format.bits_per_sample > 16 or self._resampler is not None
        # Fixed seed makes retries and different input chunk sizes reproducible.
        self._random = np.random.default_rng(0)

    def write(self, pcm: bytes) -> None:
        self.cancel.check()
        if self._finished:
            raise ValueError("Conversion has already finished")
        values = _samples(pcm, self.format)
        self.received += len(values)
        if self.received > self.source_frames:
            raise ValueError("Conversion received too many source frames")
        if self._resampler is not None:
            values = self._resampler.resample_chunk(values)
        self._emit(values)

    def _emit(self, values: NDArray[np.float64]) -> None:
        for first in range(0, len(values), 16384):
            self.cancel.check()
            block = values[first : first + 16384] * 32768
            if not np.isfinite(block).all():
                raise ValueError("Conversion produced non-finite audio")
            self.clipped_samples += int(((block < -32768) | (block > 32767)).sum())
            if self._dither:
                # Two independent uniforms give TPDF dither of two LSB peak-to-peak.
                noise = self._random.random((*block.shape, 2))
                block = block + noise[..., 0] - noise[..., 1]
            output = np.clip(np.rint(block), -32768, 32767).astype("<i2")
            if self.format.channels == 1:
                output = np.repeat(output, 2, axis=1)
            self.written += len(output)
            if self.written > self.frames:
                raise ValueError("Conversion produced too many output frames")
            self.consume(output.tobytes())

    def finish(self) -> None:
        self.cancel.check()
        if self._finished or self.received != self.source_frames:
            raise ValueError("Conversion did not receive its complete source")
        self._finished = True
        if self._resampler is not None:
            self._emit(
                self._resampler.resample_chunk(
                    np.empty((0, self.format.channels), dtype=np.float64), last=True
                )
            )
        if self.written != self.frames:
            raise ValueError("Conversion produced an incorrect audio length")
