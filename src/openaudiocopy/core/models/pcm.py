"""PCM sample geometry, independent of file containers and CD addressing."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PcmFormat:
    sample_rate: int
    channels: int
    bits_per_sample: int

    def __post_init__(self) -> None:
        for value, name in (
            (self.sample_rate, "sample rate"),
            (self.channels, "channel count"),
            (self.bits_per_sample, "sample width"),
        ):
            if type(value) is not int or value <= 0:
                raise ValueError(f"Invalid PCM {name}: {value}")

    @property
    def sample_bytes(self) -> int:
        return (self.bits_per_sample + 7) // 8

    @property
    def frame_bytes(self) -> int:
        return self.channels * self.sample_bytes

    @property
    def description(self) -> str:
        channels = {1: "mono", 2: "stereo"}.get(
            self.channels, f"{self.channels} channels"
        )
        return (
            f"{self.sample_rate / 1000:g} kHz, {self.bits_per_sample}-bit, {channels}"
        )


CD_PCM = PcmFormat(sample_rate=44100, channels=2, bits_per_sample=16)


class UnsupportedPcmFormat(ValueError):
    def __init__(self, actual: PcmFormat) -> None:
        self.actual = actual
        super().__init__(
            f"This file contains {actual.description} audio. "
            f"This operation currently supports {CD_PCM.description} audio only. "
            "The file has not been converted."
        )


def require_cd_pcm(actual: PcmFormat) -> None:
    """Guard operations whose sample processing still requires CD-format PCM."""
    if actual != CD_PCM:
        raise UnsupportedPcmFormat(actual)
