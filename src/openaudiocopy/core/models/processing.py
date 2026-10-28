"""Typed, immutable PCM transformations applied after source verification."""

from dataclasses import dataclass

from openaudiocopy.core.pcm.checksums import PcmDigest

from .normalization import NormalizationGain, NormalizationSettings
from .trimming import TrimResult
from .units import SampleFrameCount


@dataclass(frozen=True, slots=True)
class FadeSettings:
    fade_in_frames: SampleFrameCount = SampleFrameCount(0)
    fade_out_frames: SampleFrameCount = SampleFrameCount(0)

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or value < 0
            for value in (self.fade_in_frames, self.fade_out_frames)
        ):
            raise ValueError("Fade durations must be nonnegative sample-frame counts")

    @property
    def active(self) -> bool:
        return bool(self.fade_in_frames or self.fade_out_frames)


@dataclass(frozen=True, slots=True)
class PcmProcessing:
    fades: FadeSettings = FadeSettings()
    normalization: NormalizationSettings = NormalizationSettings()
    trim_silence: bool = False

    def __post_init__(self) -> None:
        if type(self.trim_silence) is not bool:
            raise ValueError("Silence trimming must be boolean")
        if not isinstance(self.normalization, NormalizationSettings):
            raise ValueError("PCM processing requires typed normalization settings")
        if not isinstance(self.fades, FadeSettings):
            raise ValueError("PCM processing requires typed fade settings")

    @property
    def active(self) -> bool:
        return self.fades.active or self.deferred

    @property
    def deferred(self) -> bool:
        return self.normalization.enabled or self.trim_silence


@dataclass(frozen=True, slots=True)
class ProcessingResult:
    source_peak: int
    output_peak: int
    normalization: NormalizationGain
    trim: TrimResult
    retained_digest: PcmDigest
