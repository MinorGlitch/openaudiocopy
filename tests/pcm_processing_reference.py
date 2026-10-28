"""Original scalar PCM operations, retained for differential verification."""

import sys
from array import array

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.normalization import NormalizationGain
from openaudiocopy.core.models.processing import PcmProcessing
from openaudiocopy.core.models.units import FRAME_BYTES, SampleFrameCount


def pcm_words(pcm: bytes) -> array[int]:
    if len(pcm) % FRAME_BYTES:
        raise ValueError("PCM must contain complete stereo frames")
    words = array("h")
    words.frombytes(pcm)
    if sys.byteorder != "little":
        words.byteswap()
    return words


def _scale(value: int, numerator: int, denominator: int) -> int:
    # Python's // rounds negative numbers down. EAC's signed division truncates
    # toward zero, including when two overlapping fades round successively.
    magnitude = abs(value) * numerator // denominator
    return -magnitude if value < 0 else magnitude


class PcmProcessor:
    def __init__(
        self,
        settings: PcmProcessing,
        frames: SampleFrameCount,
        cancel: CancellationToken,
    ) -> None:
        if type(frames) is not int or frames <= 0:
            raise ValueError("PCM processing requires a nonempty file")

        self.settings = settings
        self.frames = frames
        self.cancel = cancel
        self.position = 0

    def process(self, pcm: bytes) -> bytes:
        self.cancel.check()
        count, partial = divmod(len(pcm), FRAME_BYTES)
        end = self.position + count
        if partial or end > self.frames:
            raise ValueError("PCM does not fit the planned processing extent")

        fades = self.settings.fades
        first = self.position
        self.position = end
        if not fades.active or (
            first >= fades.fade_in_frames and end <= self.frames - fades.fade_out_frames
        ):
            return pcm

        samples = array("h")
        samples.frombytes(pcm)
        if sys.byteorder != "little":
            samples.byteswap()

        for index in range(count):
            if index % 4096 == 0:
                self.cancel.check()
            position = first + index
            fade_out = (
                fades.fade_out_frames and position > self.frames - fades.fade_out_frames
            )
            fade_in = position < fades.fade_in_frames
            if not fade_out and not fade_in:
                continue
            for channel in (0, 1):
                word = 2 * index + channel
                value = samples[word]
                if fade_out:
                    value = _scale(value, self.frames - position, fades.fade_out_frames)
                if fade_in:
                    value = _scale(value, position, fades.fade_in_frames)
                samples[word] = value

        if sys.byteorder != "little":
            samples.byteswap()
        self.cancel.check()
        return samples.tobytes()

    def finish(self) -> None:
        self.cancel.check()
        if self.position != self.frames:
            raise ValueError(
                "PCM processing ended before the planned file was complete"
            )


def apply_gain(pcm: bytes, gain: NormalizationGain, cancel: CancellationToken) -> bytes:
    """EAC extraction's post-fade gain: signed truncation, then saturation."""
    cancel.check()
    if not gain.active:
        return pcm
    samples = pcm_words(pcm)
    for index, value in enumerate(samples):
        if index % 8192 == 0:
            cancel.check()
        samples[index] = max(
            -32768, min(32767, _scale(value, gain.numerator, gain.denominator))
        )
    if sys.byteorder != "little":
        samples.byteswap()
    cancel.check()
    return samples.tobytes()
