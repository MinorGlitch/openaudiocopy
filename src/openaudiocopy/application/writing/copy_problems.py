"""What was wrong with the source read of a CD copy, in the user's terms.

A copy burns exactly what was read. Read-back then confirms the burn against
that image, so anything the read got wrong has to be shown before writing.
"""

from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR
from openaudiocopy.core.models.verification import VerificationStatus

SECTORS_PER_SECOND = 75


def _track_time(frames: int) -> str:
    seconds = frames // (FRAMES_PER_SECTOR * SECTORS_PER_SECOND)
    return f"{seconds // 60}:{seconds % 60:02d}"


def read_problems(job: JobResult, layout: DiscLayout) -> tuple[str, ...]:
    """List measured faults of the read and assumptions in the layout."""
    starts = {track.number: track.start for track in layout.tracks}
    problems: list[str] = []

    for track in job.tracks:
        recovery = track.recovery
        suspicious = recovery.suspicious_ranges
        if suspicious:
            first = suspicious[0].start - starts[track.number] * FRAMES_PER_SECTOR
            plural = "s" if len(suspicious) != 1 else ""
            problems.append(
                f"Track {track.number:02d}: {len(suspicious)} suspicious "
                f"position{plural}, the first at {_track_time(max(0, first))}"
            )
        if recovery.read_errors:
            plural = "s" if recovery.read_errors != 1 else ""
            problems.append(
                f"Track {track.number:02d}: {recovery.read_errors} read error{plural}"
            )
        if track.accuraterip.status == VerificationStatus.MISMATCH:
            problems.append(f"Track {track.number:02d} does not match AccurateRip")

    if any(result.status == VerificationStatus.MISMATCH for result in job.ctdb):
        problems.append("The disc does not match the CUETools Database")

    for track in layout.tracks:
        if track.gap_assumed and track.pregap_start < track.start:
            problems.append(
                f"Track {track.number:02d}: the higher indices could not be read "
                "and are written as none"
            )
        elif track.gap_assumed:
            problems.append(
                f"Track {track.number:02d}: the gap could not be read "
                "and is written as none"
            )
        for index in track.indices:
            if index.approximate:
                problems.append(
                    f"Track {track.number:02d} INDEX {index.number:02d} "
                    "is known to within one sector"
                )

    return tuple(problems)


def _silent_edge(end: str, frames: int) -> str:
    if frames == 1:
        return (
            f"The {end} sample of the disc cannot be read at this drive's read "
            "offset. The copy has silence in its place."
        )

    return (
        f"The {end} {frames} samples of the disc cannot be read at this drive's "
        "read offset. The copy has silence in their place."
    )


def silent_edge_notices(job: JobResult, layout: DiscLayout) -> tuple[str, ...]:
    """Say how many samples at each end of the disc the image holds as silence.

    A read offset moves what the drive delivers past one end of the disc. A
    drive that cannot read beyond that end leaves those samples out, and the
    extraction fills them with silence, as EAC does. Reading again on this
    drive gives the same result, so these are notices, not read problems.
    """
    first_frame = layout.tracks[0].pregap_start * FRAMES_PER_SECTOR
    end_frame = layout.lead_out * FRAMES_PER_SECTOR
    middle = (first_frame + end_frame) // 2

    leading = 0
    trailing = 0
    for track in job.tracks:
        for missing in track.missing_ranges:
            if missing.start < middle:
                leading += missing.frames
            else:
                trailing += missing.frames

    notices = []
    if leading:
        notices.append(_silent_edge("first", leading))
    if trailing:
        notices.append(_silent_edge("last", trailing))
    return tuple(notices)
