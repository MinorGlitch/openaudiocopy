"""Extract a complete image, then hand its checked project to the shared writer."""

import logging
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
from openaudiocopy.core.layout.discovery import LayoutIssue
from openaudiocopy.core.layout.edges import MIN_CD_LBA
from openaudiocopy.core.layout.requirements import without_undetermined_gaps
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.writing.copying import (
    project_from_image,
    starting_at_sector_zero,
    validate_copy_layout,
)
from openaudiocopy.core.writing.devices import Progress, WritableMedia, WriteOptions
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.gap_settings import GapSettingsStore
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.replacement import file_sha256

from .copy_metadata import CopyMetadata, apply_copy_metadata, read_copy_metadata
from .copy_problems import read_problems, silent_edge_notices
from .copy_storage import (
    CopyImage,
    discard_copy,
    discard_unfinished_copy,
    load_copy,
    save_copy,
)
from .project import OpenProject
from .service import CopySourceRead, WriteResult, WritingService
from .sources import inspect_source

logger = logging.getLogger(__name__)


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


def _open_boundary_reasons(issues: tuple[LayoutIssue, ...]) -> dict[int, str]:
    """Collect, by track number, why gap detection left boundaries open."""
    reasons: dict[int, list[str]] = {}
    for issue in issues:
        messages = reasons.setdefault(issue.track_number, [])
        if issue.message not in messages:
            messages.append(issue.message)

    return {number: "; ".join(messages) for number, messages in reasons.items()}


# Read-back results after which Delete image file after write removes the
# image: the disc matched it, or was not compared.
DELETES_IMAGE_AFTER = ("Matched", "Not requested")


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
        drive, layout_notices = self._copyable_source(drive, cancel, status)

        status("Reading CD-Text and disc codes")
        metadata = read_copy_metadata(drive, cancel)

        destination = (self.root / f"copy-{uuid4().hex}").resolve()
        destination.mkdir(parents=True)
        try:
            return self._read_image(
                drive,
                settings,
                destination,
                cancel,
                progress,
                mode,
                metadata=metadata,
                layout_notices=layout_notices,
            )
        except BaseException:
            # Without its record the folder cannot be opened or discarded from
            # the copy window, so a read that fails or is cancelled clears it.
            try:
                discard_unfinished_copy(destination)
            except OSError as error:
                logger.warning(
                    "Could not clear the unfinished CD copy in %s: %s",
                    destination,
                    error,
                )
            raise

    def _copyable_source(
        self,
        drive: AudioDrive,
        cancel: CancellationToken,
        status: Callable[[str], None],
    ) -> tuple[AudioDrive, tuple[str, ...]]:
        """Complete the layout and check that a copy can reproduce it."""
        status("Detecting gaps and indices")
        issues: tuple[LayoutIssue, ...] = ()
        if any(
            not t.pregap_known or not t.indices_complete for t in drive.layout.tracks
        ):
            discovery = discover_drive_layout(drive, cancel, store=self.gaps)
            issues = discovery.issues
            if isinstance(drive, HardwareDrive):
                drive = drive.with_layout(discovery.layout)

        status("Checking hidden audio")
        hidden = discover_hidden_audio(drive, cancel, store=self.gaps)
        drive = hidden.drive
        unread_prefix = False
        if isinstance(drive, HardwareDrive):
            layout = starting_at_sector_zero(drive.layout)
            unread_prefix = layout != drive.layout
            drive = drive.with_layout(layout)

        if isinstance(drive, HardwareDrive):
            # Like extraction, a copy is not withheld for a gap that could not
            # be read. The track is written without one, and the read problems
            # the user has to accept before writing say so.
            undetermined = tuple(
                track.number
                for track in drive.layout.tracks
                if track.kind == TrackKind.AUDIO
                and not (track.pregap_known and track.indices_complete)
            )
            drive = drive.with_layout(
                without_undetermined_gaps(drive.layout, undetermined)
            )

        validate_copy_layout(drive.layout, _open_boundary_reasons(issues))

        reason = hidden.discovery.reason
        if unread_prefix:
            notice = (
                "Nothing could be read before sector zero, so the copy starts "
                "at sector zero"
            )
            if reason:
                notice += f": {reason}"
            return drive, (notice,)

        if reason:
            return drive, (unchecked_prefix_notice(drive.layout, reason),)

        return drive, ()

    def _read_image(
        self,
        drive: AudioDrive,
        settings: ExtractionSettings,
        destination: Path,
        cancel: CancellationToken,
        progress: Callable[[JobProgress], None],
        mode: FetchMode,
        *,
        metadata: CopyMetadata,
        layout_notices: tuple[str, ...],
    ) -> CopyImage:
        # A disc copy keeps PCM unchanged and applies the read offset. Samples
        # that the offset puts beyond what the drive can read are filled with
        # silence, as EAC does, and the copy says how many at which end.
        settings = replace(
            settings,
            missing_samples=MissingSamples.PAD_SILENCE,
            eject_when_read=False,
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
            detail = "Incomplete source extraction"
            if job.failure is not None:
                detail = job.failure.message
            if job.log_path is not None and job.log_path.exists():
                detail += f". The extraction log is in {job.log_path.parent}"
            raise ValueError(detail)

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
        project = apply_copy_metadata(project, metadata.record)

        warnings = (
            *metadata.warnings,
            *layout_notices,
            *silent_edge_notices(job, drive.layout),
            *job.warnings,
        )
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
            read_problems=read_problems(job, drive.layout),
            metadata_summary=metadata.summary,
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
        accept_read_problems: bool = False,
        delete_image: bool = False,
    ) -> WriteResult:
        """Write a retained copy. With delete_image, EAC's Delete image file
        after write: the image goes once a disc is written and nothing says it
        differs from the image; extraction and writing reports stay."""
        checked = load_copy(image.receipt, cancel)
        if (
            checked.opened.project != image.opened.project
            or checked.image_sha256 != image.image_sha256
        ):
            raise ValueError("The retained CD copy changed")
        if checked.read_problems and not accept_read_problems:
            raise ValueError("The source disc was not read cleanly")

        source = CopySourceRead(
            read_problems=checked.read_problems,
            warnings=checked.warnings,
            read_problems_accepted=bool(checked.read_problems),
        )
        result = self.writer.write(
            checked.opened,
            media,
            options,
            cancel,
            progress,
            read_correction=read_correction,
            copy_source=source,
        )
        if not delete_image or not result.written or result.simulated:
            return result

        if result.verification_status not in DELETES_IMAGE_AFTER:
            note = (
                "The image file was kept: read-back was "
                f"{result.verification_status.lower()}."
            )
            return replace(result, notes=(*result.notes, note))
        try:
            discard_copy(checked, CancellationToken())
        except (OSError, ValueError) as error:
            warning = f"The image file could not be deleted: {error}"
            return replace(result, warnings=(*result.warnings, warning))
        note = "The image file was deleted after writing."
        return replace(result, notes=(*result.notes, note))


def unchecked_prefix_notice(layout: DiscLayout, reason: str) -> str:
    """Say how much of the area before sector zero went unchecked, and why."""
    sectors = min(0, layout.tracks[0].pregap_start) - MIN_CD_LBA
    noun = "sector" if sectors == 1 else "sectors"
    notice = (
        f"The first {sectors} {noun} of the disc could not be checked for hidden "
        f"audio. {reason}"
    )
    if not notice.endswith("."):
        notice += "."
    return notice
