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
        checksums = tuple(c for t in result.tracks for c in t.checksums)
        if checksums:
            Library(self.path).save_checksums(self.disc, checksums)
