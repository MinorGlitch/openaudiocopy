"""Bounded stereo processing with file-relative position independent of buffers."""

from openaudiocopy_kernels import pcm_fade, pcm_gain

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.normalization import NormalizationGain
from openaudiocopy.core.models.processing import PcmProcessing
from openaudiocopy.core.models.units import FRAME_BYTES, SampleFrameCount

PROCESSING_FRAMES = 4096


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

        blocks = []
        for index in range(0, count, PROCESSING_FRAMES):
            self.cancel.check()
            block = pcm[index * FRAME_BYTES : (index + PROCESSING_FRAMES) * FRAME_BYTES]
            blocks.append(
                pcm_fade(
                    block,
                    first=first + index,
                    frames=self.frames,
                    fade_in=fades.fade_in_frames,
                    fade_out=fades.fade_out_frames,
                )
            )
        self.cancel.check()
        return b"".join(blocks)

    def omit(self, frames: int) -> None:
        """Advance past frames that are left out of the file."""
        if frames < 0 or self.position + frames > self.frames:
            raise ValueError("Omitted PCM does not fit the planned processing extent")
        self.position += frames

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
    if len(pcm) % FRAME_BYTES:
        raise ValueError("PCM must contain complete stereo frames")

    blocks = []
    block_bytes = PROCESSING_FRAMES * FRAME_BYTES
    for index in range(0, len(pcm), block_bytes):
        cancel.check()
        blocks.append(
            pcm_gain(pcm[index : index + block_bytes], gain.numerator, gain.denominator)
        )
    cancel.check()
    return b"".join(blocks)
