"""Freeze the services used by an extraction and its eventual results window."""

from dataclasses import dataclass

from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.verification.ctdb.submission import CTDBSubmitter
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


@dataclass(frozen=True, slots=True)
class ExtractionContext:
    drive: AudioDrive | None
    tasks: ExtractionTasks | None = None
    encoders: EncodingQueue | None = None
    accuraterip: AccurateRipProvider | None = None
    ctdb: CTDBProvider | None = None
    # Sends the finished rip to CTDB; None leaves the rip unsent.
    ctdb_submitter: CTDBSubmitter | None = None
    mode: FetchMode = FetchMode.OFFLINE
    records: ExtractionRecords | None = None
