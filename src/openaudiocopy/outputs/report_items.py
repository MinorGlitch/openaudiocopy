"""The result lines EAC writes for each track, range or index item.

An item's lines follow EAC's order: position runs, then either "Copy aborted"
or the length and file errors, the measurements, the CRCs and the item's
status. "Copy finished" means the item was written with a position finding or
a length error; a file write error alone leaves "Copy OK" but still sets the
report's error flag, as in EAC.
"""

from collections.abc import Callable
from dataclasses import dataclass

from openaudiocopy.core.jobs.comparison import comparison_warning
from openaudiocopy.core.jobs.model import (
    FilePassResult,
    JobResult,
    LengthError,
    PassComparison,
    PassStatus,
    TrackResult,
)
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AudioFile, OutputSpan
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.pcm.checksums import PcmDigest

from .report_errors import ReportTally
from .report_files import (
    output_checked,
    output_failed,
    output_path,
    selected_pass,
)
from .report_metrics import measurement_lines
from .report_native import NativeNotes
from .report_paths import ReportPaths
from .report_positions import (
    file_positions,
    position_lines,
    position_map,
    position_time,
    sector_bounds,
)
from .report_processing import peak_lines, peak_notes, trim_lines

# EAC omits a CRC whose value is zero.
ZERO_CRC = "00000000"


@dataclass(frozen=True, slots=True)
class Item:
    """One EAC result block: the files it covers and the reads that fed them."""

    heading: str
    files: tuple[AudioFile, ...]
    passes: tuple[FilePassResult, ...]
    tracks: tuple[TrackResult, ...]


def _selected_kind(job: JobResult) -> ReadPass:
    return ReadPass.COPY if job.operation.writes_audio else ReadPass.TEST


def position_findings(job: JobResult, item: Item, tally: ReportTally) -> list[str]:
    """Position runs and the blank line after them, or nothing."""
    correction = job.details.settings.read_offset_frames if job.details else 0
    reads = tuple(read for track in item.tracks for read in track.passes)
    lines = []
    for file in item.files:
        lines.extend(position_lines(position_map(file, reads, correction)))
    if not lines:
        return []

    # As in EAC, a finding is an error only when the read was not a burst.
    if (
        job.details is not None
        and job.details.settings.read_mode != ReadMode.SEQUENTIAL
    ):
        tally.error()
    return [*lines, ""]


def _unwritten(job: JobResult, item: Item, preset: OutputPreset | None) -> bool:
    """A read file that was neither written nor reported as a write error.

    That happens when the run stopped while the file was being written. EAC
    then sets the item's tally to -1 and reports it as aborted.
    """
    if not job.operation.writes_audio:
        return False
    return any(
        not output_checked(job, file, preset) and not output_failed(job, file, preset)
        for file in item.files
    )


def item_aborted(
    job: JobResult, item: Item, preset: OutputPreset | None, tally: ReportTally
) -> bool:
    """Whether EAC would end the item with "Copy aborted"; counts the cause."""
    kind = _selected_kind(job)
    selected = selected_pass(job, item.passes)
    reads = tuple(track.pass_result(kind) for track in item.tracks)
    if any(read is not None and read.length_error for read in reads):
        return False
    if (
        selected is not None
        and selected.status == PassStatus.COMPLETE
        and all(read is not None for read in reads)
        and not _unwritten(job, item, preset)
    ):
        return False

    statuses = {read.status for read in reads if read is not None}
    if selected is not None:
        statuses.add(selected.status)
    if PassStatus.FAILED in statuses or job.failure is not None:
        tally.error()
    else:
        tally.stop()
    return True


def length_lines(
    job: JobResult, item: Item, tally: ReportTally
) -> tuple[list[str], bool]:
    """Missing samples, too many samples and file write errors, with their flags."""
    kind = _selected_kind(job)
    errors = {
        read.length_error
        for track in item.tracks
        if (read := track.pass_result(kind)) is not None and read.length_error
    }
    trimmed = job.details is not None and job.details.trim_silence
    lines = []
    finished = False
    # EAC does not report missing samples when it deletes silent blocks.
    if LengthError.MISSING_SAMPLES in errors and not trimmed:
        lines.append("     Missing samples")
        finished = True
        tally.error()
    if LengthError.TOO_MANY_SAMPLES in errors:
        lines.append("     Too many samples")
        finished = True
        tally.error()
    return lines, finished


def write_error_lines(
    job: JobResult, item: Item, preset: OutputPreset | None, tally: ReportTally
) -> list[str]:
    if not job.operation.writes_audio:
        return []
    if not any(output_failed(job, file, preset) for file in item.files):
        return []
    tally.error()
    return ["     File write error"]


def crc_lines(
    job: JobResult, item: Item, digest: Callable[[ReadPass], PcmDigest | None]
) -> list[str]:
    lines = []
    for kind in job.operation.passes:
        value = digest(kind)
        if value is not None and value.crc32 != ZERO_CRC:
            lines.append(f"     {kind.value} CRC {value.crc32}")
    return lines


def file_digest(item: Item, kind: ReadPass) -> PcmDigest | None:
    """The CRC of a file's retained source audio for one pass."""
    result = next((p for p in item.passes if p.kind == kind), None)
    if result is None or result.status != PassStatus.COMPLETE:
        return None
    if result.file.processing.trim_silence and result.processing is not None:
        return result.processing.retained_digest
    return result.source_digest or result.digest


def measured_lines(job: JobResult, item: Item, quality_scope: str) -> list[str]:
    return peak_lines(job, item.passes) + measurement_lines(
        job, item.passes, quality_scope
    )


def _overlaps(ranges: tuple[SampleRange, ...], spans: tuple[OutputSpan, ...]) -> bool:
    return any(
        region.start < span.source.end and span.source.start < region.end
        for region in ranges
        for span in spans
    )


def _within(
    ranges: tuple[SampleRange, ...], spans: tuple[OutputSpan, ...]
) -> list[SampleRange]:
    """Parts of output-position ranges that fall in the item's files."""
    parts = []
    for region in ranges:
        for span in spans:
            first = max(region.start, span.source.start)
            last = min(region.end, span.source.end)
            if first < last:
                parts.append(SampleRange(first, last))
    return parts


def _comparison_notes(
    job: JobResult, item: Item, track: TrackResult, notes: NativeNotes
) -> None:
    """State a track's Test and Copy comparison once, in its item."""
    if job.operation != ExtractionOperation.TEST_COPY:
        return
    if track.comparison == PassComparison.MATCH:
        return

    # The run's warning says the same. Not run and Incomplete follow from the
    # passes' own lines or from how the run ended, so they get no line.
    notes.cover(comparison_warning(track))
    if track.comparison == PassComparison.MISMATCH:
        notes.item(item.heading, "Test and copy results do not match")
    elif track.comparison in (
        PassComparison.NOT_COMPARABLE,
        PassComparison.UNCONFIRMED,
    ):
        notes.item(item.heading, f"Test and copy: {track.comparison.value}")
    for line in _difference_lines(job, item, track):
        notes.item(item.heading, line)


def _difference_lines(job: JobResult, item: Item, track: TrackResult) -> list[str]:
    """Where a track's Test and Copy audio differ in the item's files."""
    correction = job.details.settings.read_offset_frames if job.details else 0
    # A heading of one track already names it.
    prefix = f"Track {track.number:2d}: " if len(item.tracks) > 1 else ""

    lines = []
    for region in track.test_copy_differences:
        positions = file_positions(item.files, region, correction)
        if not positions:
            continue
        seconds = min(second for _, second in positions)
        first, last = sector_bounds(region)
        lines.append(
            f"{prefix}Test and Copy differ at {position_time(seconds)} "
            f"(sectors {first}\u2013{last})"
        )
    return lines


def native_item_notes(
    job: JobResult, item: Item, preset: OutputPreset | None, notes: NativeNotes
) -> None:
    """Facts about an item that EAC's block has no line for."""
    paths = ReportPaths.for_job(job)
    heading = item.heading
    spans = tuple(span for file in item.files for span in file.spans)
    for track in item.tracks:
        for read in track.passes:
            if read.status != PassStatus.COMPLETE:
                notes.item(heading, f"{read.kind.value} pass: {read.status.value}")
            if _overlaps(read.missing_ranges, spans):
                notes.item(
                    heading,
                    f"{read.kind.value}: Unavailable audio was replaced with "
                    "silence; source coverage is incomplete",
                )
            omitted = _within(read.omitted_ranges, spans)
            if omitted:
                frames = sum(region.frames for region in omitted)
                notes.item(
                    heading,
                    f"{read.kind.value}: {frames} unavailable stereo sample frames "
                    "were left out of the file",
                )
        _comparison_notes(job, item, track, notes)

    for result in item.passes:
        if result.status != PassStatus.COMPLETE:
            continue
        for line in trim_lines(result):
            notes.item(heading, line)
        if result.file.processing.active and result.digest is not None:
            if result.source_digest is not None:
                notes.item(
                    heading,
                    f"Source {result.kind.value} CRC {result.source_digest.crc32}",
                )
            notes.item(heading, f"Output {result.kind.value} CRC {result.digest.crc32}")

    for line in peak_notes(job, item.passes):
        notes.item(heading, line)

    # An aborted block shows no CRC; the passes that did finish keep theirs.
    selected = selected_pass(job, item.passes)
    if selected is None or selected.status != PassStatus.COMPLETE:
        for kind in job.operation.passes:
            digest = file_digest(item, kind)
            if digest is not None:
                notes.item(heading, f"{kind.value} CRC {digest.crc32}")

    kind = _selected_kind(job)
    read = any(
        (result := track.pass_result(kind)) is not None
        and (result.status == PassStatus.COMPLETE or result.length_error)
        for track in item.tracks
    )
    if job.operation.writes_audio and read:
        for file in item.files:
            if not output_checked(job, file, preset):
                path = paths.file(output_path(job, file, preset))
                notes.item(heading, f"Output not published: {path}")
