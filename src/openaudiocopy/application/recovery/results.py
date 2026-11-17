"""Combine measurements across attempts while keeping each original report."""

from dataclasses import replace

from openaudiocopy.core.extraction.conflicts import ReadConflicts
from openaudiocopy.core.jobs.comparison import compare_passes
from openaudiocopy.core.jobs.model import (
    FilePassResult,
    JobResult,
    PassResult,
    PassStatus,
    ReadPass,
    TrackResult,
)
from openaudiocopy.core.models.recovery import RecoveryReport, RecoveryStatus


def _reads(old: RecoveryReport, new: RecoveryReport) -> RecoveryReport:
    status = new.status
    if status == RecoveryStatus.NOT_RUN:
        status = old.status
    elif status in (
        RecoveryStatus.CONSISTENT,
        RecoveryStatus.C2_CLEAN,
    ) and old.status in (
        RecoveryStatus.RECOVERED,
        RecoveryStatus.UNRESOLVED,
        RecoveryStatus.INCOMPLETE,
    ):
        status = RecoveryStatus.RECOVERED
    conflicts = ReadConflicts()
    conflicts.include(old.conflicting_read_ranges)
    conflicts.compacted = old.conflicting_ranges_compacted or conflicts.compacted
    ordering = ReadConflicts()
    ordering.include(old.conflicting_order_ranges)
    ordering.compacted = old.conflicting_order_ranges_compacted or ordering.compacted
    return replace(
        ordering.add_to(conflicts.add_to(new), ordering=True),
        status=status,
        attempts=old.attempts + new.attempts,
        independent_reads=old.independent_reads + new.independent_reads,
        nonfresh_reads=old.nonfresh_reads + new.nonfresh_reads,
        read_errors=old.read_errors + new.read_errors,
        cache_read_errors=old.cache_read_errors + new.cache_read_errors,
        c2_marked_frames=old.c2_marked_frames + new.c2_marked_frames,
        shifted_reads=old.shifted_reads + new.shifted_reads,
        alignment_rejections=old.alignment_rejections + new.alignment_rejections,
        partial_overlap_reads=old.partial_overlap_reads + new.partial_overlap_reads,
        baseline_sectors=old.baseline_sectors + new.baseline_sectors,
        requested_sectors=old.requested_sectors + new.requested_sectors,
        recovered_ranges=tuple(
            dict.fromkeys((*old.recovered_ranges, *new.recovered_ranges))
        ),
        boundary_limited_ranges=tuple(
            dict.fromkeys((*old.boundary_limited_ranges, *new.boundary_limited_ranges))
        ),
        reconstructed_spans=(*old.reconstructed_spans, *new.reconstructed_spans)[:4096],
        reconstructed_frames=old.reconstructed_frames + new.reconstructed_frames,
        omitted_source_spans=old.omitted_source_spans
        + new.omitted_source_spans
        + max(0, len(old.reconstructed_spans) + len(new.reconstructed_spans) - 4096),
    )


def _pass(old: PassResult | None, new: PassResult) -> PassResult:
    if old is None:
        return new
    if new.status == PassStatus.NOT_STARTED:
        return old
    return replace(
        new,
        recovery=_reads(old.recovery, new.recovery),
        duration_seconds=old.duration_seconds + new.duration_seconds,
        read_commands=old.read_commands + new.read_commands,
        nonfresh_commands=old.nonfresh_commands + new.nonfresh_commands,
    )


def _track(old: TrackResult, new: TrackResult) -> TrackResult:
    passes = {read.kind: read for read in old.passes}
    for read in new.passes:
        passes[read.kind] = _pass(passes.get(read.kind), read)
    updated = replace(new, passes=tuple(passes.values()))
    return replace(updated, comparison=compare_passes(updated))


def _file(old: FilePassResult | None, new: FilePassResult) -> FilePassResult:
    if old is None:
        return new
    if new.status == PassStatus.NOT_STARTED:
        return old
    first, last = old.measurements, new.measurements
    return replace(
        new,
        measurements=replace(
            last,
            read_seconds=first.read_seconds + last.read_seconds,
            processing_seconds=first.processing_seconds + last.processing_seconds,
            baseline_sectors=first.baseline_sectors + last.baseline_sectors,
            requested_sectors=first.requested_sectors + last.requested_sectors,
            shared_read=first.shared_read or last.shared_read,
        ),
    )


def _including_collection(job: JobResult) -> JobResult:
    """A later retry must account for reads saved during database recovery too."""
    tracks = {track.number: track for track in job.tracks}
    files = {(item.file.filename, item.kind): item for item in job.file_passes}
    for recovery in job.database_recovery:
        for collected in recovery.reads:
            track = tracks[collected.track]
            passes = {item.kind: item for item in track.passes}
            old = passes.get(
                ReadPass.COPY, PassResult(ReadPass.COPY, PassStatus.NOT_STARTED)
            )
            passes[ReadPass.COPY] = replace(
                old,
                duration_seconds=old.duration_seconds + collected.duration_seconds,
                read_commands=old.read_commands + collected.read_commands,
                nonfresh_commands=old.nonfresh_commands + collected.nonfresh_commands,
                recovery=_reads(old.recovery, collected.recovery),
            )
            tracks[track.number] = replace(track, passes=tuple(passes.values()))
            for name, metrics in collected.files:
                file = files.get((name, ReadPass.COPY))
                if file is None:
                    continue
                old_metrics = file.measurements
                files[name, ReadPass.COPY] = replace(
                    file,
                    measurements=replace(
                        old_metrics,
                        read_seconds=old_metrics.read_seconds + metrics.read_seconds,
                        baseline_sectors=old_metrics.baseline_sectors
                        + metrics.baseline_sectors,
                        requested_sectors=old_metrics.requested_sectors
                        + metrics.requested_sectors,
                        shared_read=old_metrics.shared_read or metrics.shared_read,
                    ),
                )
    return replace(
        job, tracks=tuple(tracks.values()), file_passes=tuple(files.values())
    )


def combine_attempts(old: JobResult, new: JobResult) -> JobResult:
    original = old
    old = _including_collection(old)
    tracks = {track.number: track for track in old.tracks}
    files = {(item.file.filename, item.kind): item for item in old.file_passes}
    previous = replace(
        original, earlier_attempts=(), saved_audio=None, repair_audio=None
    )
    return replace(
        new,
        tracks=tuple(_track(tracks[track.number], track) for track in new.tracks),
        file_passes=tuple(
            _file(files.get((item.file.filename, item.kind)), item)
            for item in new.file_passes
        ),
        earlier_attempts=(previous,)
        if original.before_database_recovery is not None
        else (*old.earlier_attempts, previous),
    )
