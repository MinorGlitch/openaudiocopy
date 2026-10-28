"""Peak normalization choices and the exact gain resolved for one output file."""

from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True, slots=True)
class NormalizationSettings:
    enabled: bool = False
    target_percent: int = 98
    lower_percent: int = 85
    upper_percent: int = 99

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or any(
            type(value) is not int or not 0 <= value <= 100
            for value in (self.target_percent, self.lower_percent, self.upper_percent)
        ):
            raise ValueError("Normalization percentages must be integers from 0 to 100")
        if self.lower_percent > self.upper_percent:
            raise ValueError("Lower normalization threshold exceeds upper threshold")

    @staticmethod
    def amplitude(percent: int) -> int:
        # Use the same conversion for defaults and edited settings.
        return percent * 32767 // 100


class NormalizationDecision(StrEnum):
    DISABLED = "Disabled"
    SILENCE = "Silent audio"
    WITHIN_THRESHOLDS = "Within thresholds"
    APPLIED = "Applied"


@dataclass(frozen=True, slots=True)
class NormalizationGain:
    decision: NormalizationDecision = NormalizationDecision.DISABLED
    numerator: int = 1
    denominator: int = 1

    @property
    def active(self) -> bool:
        return self.numerator != self.denominator


def normalization_gain(settings: NormalizationSettings, peak: int) -> NormalizationGain:
    if type(peak) is not int or not 0 <= peak <= 32768:
        raise ValueError("Peak must be a signed 16-bit sample magnitude")
    if not settings.enabled:
        return NormalizationGain()
    if peak == 0:
        return NormalizationGain(NormalizationDecision.SILENCE)
    if (
        settings.amplitude(settings.lower_percent)
        <= peak
        <= settings.amplitude(settings.upper_percent)
    ):
        return NormalizationGain(NormalizationDecision.WITHIN_THRESHOLDS)
    return NormalizationGain(
        decision=NormalizationDecision.APPLIED,
        numerator=settings.amplitude(settings.target_percent),
        denominator=peak,
    )


DEFAULT_NORMALIZATION = NormalizationSettings()
