"""Extract a complete image, then hand its checked project to the shared writer."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.hidden_audio import discover_hidden_audio
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.writing.copying import project_from_image, validate_copy_layout
from openaudiocopy.core.writing.devices import Progress, WritableMedia, WriteOptions
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.gap_settings import GapSettingsStore
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.replacement import file_sha256

from .copy_metadata import apply_copy_metadata, read_copy_metadata
from .copy_storage import CopyImage, load_copy, save_copy
from .project import OpenProject
from .service import WriteResult, WritingService
from .sources import inspect_source


def _non_silent_prefix(
    source: FileSource, frames: int, cancel: CancellationToken
) -> bool:
    nonzero = False

    def inspect(block: bytes) -> None:
        nonlocal nonzero
        nonzero |= any(block)

    source.stream(
        (SampleRange(SampleFramePosition(0), SampleFramePosition(frames)),),
        cancel,
        inspect,
    )
    return nonzero


class DiscCopyService:
    def __init__(
        self,
        writer: WritingService,
        root: Path,
        *,
        accuraterip: AccurateRipProvider | None = None,
        ctdb: CTDBProvider | None = None,
        gaps: GapSettingsStore | None = None,
    ) -> None:
        self.writer = writer
        self.root = root
        self.accuraterip = accuraterip
        self.ctdb = ctdb
        self.gaps = gaps

    def prepare(
        self,
        drive: AudioDrive,
        settings: ExtractionSettings,
        cancel: CancellationToken,
        progress: Callable[[JobProgress], None],
        status: Callable[[str], None],
        *,
        mode: FetchMode = FetchMode.OFFLINE,
    ) -> CopyImage:
        cancel.check()
        status("Detecting gaps and indices")
        if any(
            not t.pregap_known or not t.indices_complete for t in drive.layout.tracks
        ):
            discovery = discover_drive_layout(drive, cancel, store=self.gaps)
            if isinstance(drive, HardwareDrive):
                drive = drive.with_layout(discovery.layout)
        status("Checking hidden audio")
        hidden = discover_hidden_audio(drive, cancel, store=self.gaps)
        drive = hidden.drive
        validate_copy_layout(drive.layout)
        status("Reading CD-Text and disc codes")
        metadata, notices = read_copy_metadata(drive, cancel)
        if hidden.discovery.reason:
            notices += (
                "Earlier first-track audio could not be fully checked: "
                f"{hidden.discovery.reason}",
            )

        destination = (self.root / f"copy-{uuid4().hex}").resolve()
        destination.mkdir(parents=True)
        # A disc copy keeps PCM unchanged. Offset correction is still applied,
        # but unavailable samples cannot be replaced with silence and then burnt.
        settings = replace(
            settings, missing_samples=MissingSamples.ERROR, eject_when_read=False
        )
        plan = make_plan(
            drive.info,
            drive.layout,
            tuple(t.number for t in drive.layout.tracks),
            {},
            destination,
            settings,
            output_mode=OutputMode.IMAGE,
        )
        job = extract(
            plan,
            drive,
            cancel,
            progress,
            self.accuraterip,
            mode,
            ctdb_provider=self.ctdb,
        )
        if job.phase == JobPhase.CANCELLED:
            raise JobCancelled("Source extraction cancelled")
        if (
            job.phase != JobPhase.COMPLETED
            or len(job.outputs) != 1
            or not job.outputs[0].checked
        ):
            detail = (
                job.failure.message
                if job.failure is not None
                else "Incomplete source extraction"
            )
            raise ValueError(
                f"{detail}. Extraction results remain in {plan.output_directory}"
            )

        cancel.check()
        output = job.outputs[0]
        source = inspect_source(output.path, cancel)
        if not isinstance(source.audio, FileSource) or source.conversion:
            raise ValueError("A CD copy requires unchanged CD-format PCM")
        first = int(plan.output.files[0].spans[0].source.start)
        prefix = first < 0 and _non_silent_prefix(source.audio, -first, cancel)
        project = project_from_image(
            drive.layout,
            source.name,
            first,
            source.frames,
            non_silent_prefix=prefix,
        )
        project = apply_copy_metadata(project, metadata)
        warnings = (*notices, *job.warnings)
        if prefix:
            warnings += (
                "This copy contains audio before sector zero; "
                "a recorder must support that prefix.",
            )
        opened = OpenProject(project, (source,), warnings)
        image = CopyImage(
            receipt=destination / "copy.json",
            opened=opened,
            source_device=drive.info.identifier,
            source_media=drive.layout.media_id,
            source_toc=drive.layout.toc_hash,
            image=output.path,
            image_sha256=file_sha256(output.path, cancel),
            warnings=warnings,
        )
        save_copy(image, cancel)
        return image

    def write(
        self,
        image: CopyImage,
        media: WritableMedia,
        options: WriteOptions,
        cancel: CancellationToken,
        progress: Progress,
        *,
        read_correction: int = 0,
    ) -> WriteResult:
        checked = load_copy(image.receipt, cancel)
        if (
            checked.opened.project != image.opened.project
            or checked.image_sha256 != image.image_sha256
        ):
            raise ValueError("The retained CD copy changed")
        return self.writer.write(
            checked.opened,
            media,
            options,
            cancel,
            progress,
            read_correction=read_correction,
        )
