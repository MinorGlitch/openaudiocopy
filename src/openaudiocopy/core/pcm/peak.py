"""True signed-16 stereo peaks, including both channels and short final blocks."""

from openaudiocopy_kernels import pcm_peak


class PeakMeter:
    def __init__(self) -> None:
        self.peak = 0

    def update(self, pcm: bytes) -> None:
        self.peak = max(self.peak, pcm_peak(pcm))
