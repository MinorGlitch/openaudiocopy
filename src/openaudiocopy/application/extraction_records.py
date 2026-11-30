"""Persist checksum history against the metadata captured when a job starts."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.repository import Library


@dataclass(frozen=True, slots=True)
class ExtractionRecords:
    path: Path
    disc: DiscRecord

    def save(self, result: JobResult) -> None:
        # Later reads are matched against this history, so audio the drive
        # could not confirm stays out of it.
        confirmed = [
            track
            for track in result.tracks
            if not any(read.recovery.suspicious_ranges for read in track.passes)
        ]
        checksums = tuple(c for track in confirmed for c in track.checksums)
        if checksums:
            Library(self.path).save_checksums(self.disc, checksums)
