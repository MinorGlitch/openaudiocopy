"""Measured extraction work, separate from read agreement and audio correctness."""

from dataclasses import dataclass

from .units import SampleRange


@dataclass(frozen=True, slots=True)
class ReadEffort:
    """One secure block's raw source extent and requested audio-sector work.

    Baseline is the planned clean acquisitions (one with C2, two without),
    including their overlap and varied command boundaries. Requested work is the
    sectors of every attempted acquisition, including failed, rejected or cached
    responses. Commands that only set the reading up are not counted: those that
    take a start position, and cache-displacement commands inside a hardware
    adapter. A clean read therefore requests exactly its baseline.
    """

    source: SampleRange
    baseline_sectors: int
    requested_sectors: int


@dataclass(frozen=True, slots=True)
class ExtractionMeasurements:
    """A file's measured reading/processing time and secure-reader effort.

    A packet used by multiple index files contributes its full observed duration
    and work to each file. Such inclusive measurements must not be summed to
    obtain the duration or work of the whole disc.
    """

    read_seconds: float = 0.0
    processing_seconds: float = 0.0
    baseline_sectors: int = 0
    requested_sectors: int = 0
    shared_read: bool = False

    @property
    def duration_seconds(self) -> float:
        return self.read_seconds + self.processing_seconds

    @property
    def quality_tenths(self) -> int | None:
        if self.baseline_sectors <= 0 or self.requested_sectors < self.baseline_sectors:
            return None
        return 1000 * self.baseline_sectors // self.requested_sectors
