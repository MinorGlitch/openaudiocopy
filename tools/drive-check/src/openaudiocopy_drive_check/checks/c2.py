"""C2: reads that return C2 error pointers, and Examine C2 Feature."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware.detection.c2_examination import (
    C2Examination,
    ExaminationProgress,
    examine_c2,
)

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Status
from .common import probe_start


def read_c2(context: CheckContext, cancel: CancellationToken) -> Outcome:
    """Read with C2 pointers in a session that may send C2 commands."""
    drive = context.require_drive(cancel)
    count = SectorCount(min(drive.info.max_read_sectors, 24))
    start = probe_start(drive.layout)
    with drive.inspect(cancel) as session:
        block = session.read(start, count, cancel, c2=True)

    if block.c2_masks is None:
        raise NotSupported("The read returned no C2 pointers")
    marked = len(block.c2_masks) - block.c2_masks.count(0)
    facts = {"start": start, "sectors": count, "frames_marked": marked}
    return Outcome(
        Status.PASSED,
        f"{count} sectors with C2 pointers; {marked} stereo frames marked",
        facts,
    )


def examine(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    reported: list[int] = []

    def progress(update: ExaminationProgress) -> None:
        percent = 100 * update.scanned // max(1, update.total)
        if not reported or percent >= reported[-1] + 10:
            reported.append(percent)
            context.log(f"Examine C2: {percent}%")

    result = examine_c2(drive, cancel, progress=progress)
    facts = {"result": result.value}
    if result == C2Examination.NO_C2_READS:
        raise NotSupported(result.value)
    return Outcome(Status.PASSED, result.value, facts)


TESTS = (
    DriveTest(
        key="read-c2",
        group=Group.C2,
        name="Read with C2 pointers",
        description="Reads audio with C2 error pointers and counts marked frames.",
        run=read_c2,
    ),
    DriveTest(
        key="examine-c2",
        group=Group.C2,
        name="Examine C2 Feature",
        description=(
            "Scans the disc for C2 reports and rereads them, as EAC does. "
            "Reads the whole disc when it finds none."
        ),
        run=examine,
    ),
)
