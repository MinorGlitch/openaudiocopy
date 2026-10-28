"""Catalog choices use seconds; planned output processing uses sample frames."""

from dataclasses import dataclass

from .processing import FadeSettings, PcmProcessing
from .units import SAMPLE_RATE, SampleFrameCount


@dataclass(frozen=True, slots=True)
class CatalogSettings:
    start_seconds: int = 60
    length_seconds: int = 15
    fade_in_seconds: int = 2
    fade_out_seconds: int = 2

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or not 0 <= value <= 9999
            for value in (
                self.start_seconds,
                self.length_seconds,
                self.fade_in_seconds,
                self.fade_out_seconds,
            )
        ):
            raise ValueError("Catalog times must be whole seconds from 0 to 9999")
        if self.length_seconds == 0:
            raise ValueError("Catalog file length must be greater than zero")
        if max(self.fade_in_seconds, self.fade_out_seconds) > self.length_seconds:
            raise ValueError(
                "Each catalog fade must not exceed the catalog file length"
            )

    @property
    def processing(self) -> PcmProcessing:
        return PcmProcessing(
            fades=FadeSettings(
                fade_in_frames=SampleFrameCount(self.fade_in_seconds * SAMPLE_RATE),
                fade_out_frames=SampleFrameCount(self.fade_out_seconds * SAMPLE_RATE),
            ),
        )
