"""Reading: ordinary sector reads, and one track through the extraction job."""

import shutil

from openaudiocopy.application.extraction import extract
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, TrackStatus
from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider

from ..context import CheckContext
from ..model import DriveTest, Group, Outcome, Status
from .common import audio_tracks, digest, is_silent, probe_start, shortest_track


def read_sectors(context: CheckContext, cancel: CancellationToken) -> Outcome:
    """Read one transfer at the start, middle and end of the audio."""
    drive = context.require_drive(cancel)
    layout = drive.layout
    tracks = audio_tracks(layout)
    shortest = min(track.end - track.start for track in tracks)
    count = SectorCount(min(drive.info.max_read_sectors, 27, shortest))
    middle = tracks[len(tracks) // 2]
    positions = {
        "start": tracks[0].start,
        "middle": SectorAddress(
            max(middle.start, (middle.start + middle.end) // 2 - count)
        ),
        "end": SectorAddress(tracks[-1].end - count),
    }

    reads = {}
    with drive.open(layout.media_id, cancel=cancel) as session:
        for name, start in positions.items():
            block = session.read(start, count, cancel)
            reads[name] = {
                "start": start,
                "sectors": count,
                "bytes": len(block.pcm),
                "silent": is_silent(block),
                "sha256": digest(block.pcm),
            }
            context.log(f"Read {count} sectors at {start} ({name})")

    audible = sum(1 for read in reads.values() if not read["silent"])
    detail = f"Read 3 × {count} sectors; {audible} of 3 contain audio"
    return Outcome(Status.PASSED, detail, {"reads": reads})


def repeat_read(context: CheckContext, cancel: CancellationToken) -> Outcome:
    """Read the same place twice, elsewhere in between, and compare the audio."""
    drive = context.require_drive(cancel)
    layout = drive.layout
    start = probe_start(layout)
    last = audio_tracks(layout)[-1]
    count = SectorCount(min(drive.info.max_read_sectors, 27, last.end - last.start))
    away = SectorAddress(last.end - count)

    with drive.open(layout.media_id, cancel=cancel) as session:
        first = session.read(start, count, cancel)
        session.read(away, count, cancel)
        second = session.read(start, count, cancel)

    facts = {
        "start": start,
        "sectors": count,
        "first_sha256": digest(first.pcm),
        "second_sha256": digest(second.pcm),
        "fresh_reads": first.fresh and second.fresh,
    }
    if first.pcm != second.pcm:
        return Outcome(
            Status.FAILED,
            f"Two reads at sector {start} returned different audio",
            facts,
        )
    return Outcome(Status.PASSED, f"Two reads at sector {start} match", facts)


def secure_extraction(context: CheckContext, cancel: CancellationToken) -> Outcome:
    """Copy the shortest track in Secure mode through the application's job."""
    drive = context.configured_drive(cancel)
    layout = drive.layout
    track = shortest_track(layout)
    destination = context.scratch / "extraction"
    shutil.rmtree(destination, ignore_errors=True)
    destination.mkdir(parents=True)

    # Read only: the tray stays unlocked and the drive keeps its speed.
    secure = drive.secure_settings or SecureSettings(bypass_cache=False)
    settings = ExtractionSettings(
        read_mode=ReadMode.SECURE,
        secure=secure,
        read_offset_frames=SampleFrameOffset(context.read_offset or 0),
        offset_description="Drive Check",
        use_accuraterip=context.online or context.virtual,
        speed=SpeedSettings(keep_current=True),
        lock_tray=False,
        eject_when_read=False,
    )
    plan = make_plan(drive.info, layout, [track.number], {}, destination, settings)
    provider = None
    if settings.use_accuraterip:
        provider = AccurateRipProvider(context.resources())

    phases: list[JobPhase] = []

    def progress(update: JobProgress) -> None:
        if not phases or phases[-1] != update.phase:
            phases.append(update.phase)
            context.log(f"Extraction: {update.phase.value}")

    try:
        result = extract(
            plan,
            drive,
            cancel,
            progress,
            provider,
            context.fetch_mode,
        )
    finally:
        shutil.rmtree(destination, ignore_errors=True)

    copied = result.tracks[0]
    checksums = {
        f"{checksum.definition.algorithm.value} {checksum.purpose}": checksum.value
        for checksum in copied.checksums
    }
    recovery = copied.recovery
    facts = {
        "track": track.number,
        "sectors": track.end - track.start,
        "phase": result.phase.value,
        "track_status": copied.status.value,
        "checksums": checksums,
        "accuraterip": copied.accuraterip.display_status,
        "read_offset": settings.read_offset_frames,
        "secure_settings": repr(secure),
        "recovery": {
            "status": recovery.status.value,
            "read_commands": recovery.read_commands,
            "read_errors": recovery.read_errors,
            "c2_marked_frames": recovery.c2_marked_frames,
            "reread_ranges": len(recovery.reread_ranges),
            "suspicious_ranges": len(recovery.suspicious_ranges),
        },
        "failure": result.failure.message if result.failure else "",
        "warnings": list(result.warnings),
    }
    if result.phase == JobPhase.CANCELLED:
        return Outcome(Status.CANCELLED, "Extraction cancelled", facts)
    if result.phase != JobPhase.COMPLETED or copied.status != TrackStatus.WRITTEN:
        reason = result.failure.message if result.failure else copied.status.value
        return Outcome(Status.FAILED, f"Track {track.number}: {reason}", facts)

    detail = (
        f"Track {track.number} copied; AccurateRip: {copied.accuraterip.display_status}"
    )
    return Outcome(Status.PASSED, detail, facts)


TESTS = (
    DriveTest(
        key="read-sectors",
        group=Group.READING,
        name="Read sectors",
        description="Reads audio at the start, middle and end of the disc.",
        run=read_sectors,
    ),
    DriveTest(
        key="repeat-read",
        group=Group.READING,
        name="Repeat read matches",
        description="Reads one place twice, with a read elsewhere between them.",
        run=repeat_read,
    ),
    DriveTest(
        key="secure-extraction",
        group=Group.READING,
        name="Secure extraction of one track",
        description=(
            "Copies the shortest track in Secure mode through the normal "
            "extraction job into a temporary folder, then deletes it."
        ),
        run=secure_extraction,
        # Secure mode needs the cache handling Detect Read Features finds.
        needs="detect-features",
        ready=lambda context: (
            context.drive is not None and context.drive.secure_settings is not None
        ),
    ),
)
