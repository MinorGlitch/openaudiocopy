"""Writing: the recorder and its disc, a capacity test, a simulated write,
erasing and burning EAC's offset test CD, through the application's writing
service. Only inspecting the disc is read-only; the rest asks first and runs
only on a blank or erasable disc.
"""

from collections.abc import Callable
from dataclasses import asdict

from openaudiocopy.application.writing.calibration import write_offset_test_cd
from openaudiocopy.application.writing.calibration_files import offset_test_project
from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import (
    WritableMedia,
    WriteOptions,
    WriteProgress,
)

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Safety, Skipped, Status

# The recorder chooses its own writing speed.
RECORDER_DEFAULT_SPEED = 0


def inspected_media(
    context: CheckContext, cancel: CancellationToken
) -> tuple[WritingService, WritableMedia]:
    service = context.writing()
    recorder = context.recorder(service, cancel)
    media = service.inspect(recorder, cancel)
    context.log(f"Recorder {recorder.name}: {media.kind}, blank {media.blank}")
    return service, media


def progress_logger(context: CheckContext) -> Callable[[WriteProgress], None]:
    reported: list[tuple[str, int]] = []

    def progress(update: WriteProgress) -> None:
        percent = 100 * update.completed // update.total if update.total else 0
        step = (update.stage.value, percent // 10)
        if not reported or reported[-1] != step:
            reported.append(step)
            context.log(f"{update.stage.value}: {percent}%")

    return progress


def require_blank(media: WritableMedia) -> None:
    if not media.blank or media.kind not in ("CD-R", "CD-RW"):
        raise Skipped(f"Insert a blank CD-R or CD-RW (the drive holds {media.kind})")


def media_facts(media: WritableMedia) -> dict[str, object]:
    return {
        "recorder": media.recorder.name,
        "kind": media.kind,
        "blank": media.blank,
        "erasable": media.erasable,
        "capacity_sectors": media.capacity,
        "speeds_kbps": list(media.speeds),
        "capabilities": asdict(media.capabilities),
        "status": media.details.status.value if media.details.status else None,
        "manufacturer": media.details.manufacturer,
    }


def inspect_recorder(context: CheckContext, cancel: CancellationToken) -> Outcome:
    _service, media = inspected_media(context, cancel)
    state = "blank" if media.blank else "recorded"
    detail = f"{media.kind}, {state}, {media.capacity} sectors"
    if media.erasable:
        detail += ", erasable"
    if media.details.manufacturer:
        detail += f", {media.details.manufacturer}"
    return Outcome(Status.PASSED, detail, media_facts(media))


def capacity_test(context: CheckContext, cancel: CancellationToken) -> Outcome:
    service, media = inspected_media(context, cancel)
    require_blank(media)
    if media.capabilities.capacity_test is not True:
        raise NotSupported("This recorder cannot test a disc's capacity")

    tested = service.test_capacity(
        media, RECORDER_DEFAULT_SPEED, cancel, progress_logger(context)
    )
    facts = asdict(tested)
    detail = (
        f"Nominal {tested.nominal} sectors; the simulated write reached "
        f"{tested.reached} of {tested.tested}"
    )
    return Outcome(Status.PASSED, detail, facts)


def write_outcome(result: WriteResult) -> Outcome:
    facts = {
        "status": result.status,
        "written": result.written,
        "simulated": result.simulated,
        "verification": result.verification_status,
        "completion": result.completion_status,
        "error": result.error,
        "warnings": list(result.warnings),
        "notes": list(result.notes),
    }
    if result.status == "Cancelled":
        return Outcome(Status.CANCELLED, "Writing cancelled", facts)
    if result.error:
        return Outcome(Status.FAILED, f"{result.status}: {result.error}", facts)
    return Outcome(Status.PASSED, result.status, facts)


def simulated_write(context: CheckContext, cancel: CancellationToken) -> Outcome:
    service, media = inspected_media(context, cancel)
    require_blank(media)
    if media.capabilities.simulation is False:
        raise NotSupported("This recorder cannot simulate a write")

    options = WriteOptions(simulate=True, verify=False)
    result = service.write(
        offset_test_project(), media, options, cancel, progress_logger(context)
    )
    return write_outcome(result)


def quick_erase(context: CheckContext, cancel: CancellationToken) -> Outcome:
    service, media = inspected_media(context, cancel)
    if media.kind != "CD-RW" or not media.erasable:
        raise Skipped(f"Insert an erasable CD-RW (the drive holds {media.kind})")

    service.erase(media, cancel, progress_logger(context), quick=True)
    context.forget_disc()
    return Outcome(Status.PASSED, "The CD-RW was erased (quick)")


def burn_offset_test_cd(context: CheckContext, cancel: CancellationToken) -> Outcome:
    service, media = inspected_media(context, cancel)
    require_blank(media)

    # No write offset: the disc measures the combined read/write offset.
    options = WriteOptions(write_offset=0)
    write_offset_test_cd(service, media, options, cancel, progress_logger(context))
    context.forget_disc()
    return Outcome(
        Status.PASSED,
        "Offset test CD written; run Detect read offset with it next",
    )


TESTS = (
    DriveTest(
        key="inspect-recorder",
        group=Group.WRITING,
        name="Inspect recorder and disc",
        description="Asks the writer for the recorder's disc, speeds and features.",
        run=inspect_recorder,
    ),
    DriveTest(
        key="capacity-test",
        group=Group.WRITING,
        name="Test CD-R capacity",
        description="A simulated write past the disc's capacity; nothing is recorded.",
        run=capacity_test,
        safety=Safety.CHANGES_DRIVE,
        confirmation=(
            "Simulated 95-minute write on the blank disc. Nothing is recorded."
        ),
    ),
    DriveTest(
        key="simulated-write",
        group=Group.WRITING,
        name="Simulated write (test write)",
        description="Test-writes EAC's offset test CD; nothing is recorded.",
        run=simulated_write,
        safety=Safety.CHANGES_DRIVE,
        confirmation="Simulated write of the offset test CD. Nothing is recorded.",
    ),
    DriveTest(
        key="quick-erase",
        group=Group.WRITING,
        name="Quick-erase CD-RW",
        description="Erases the CD-RW in the drive (quick erase).",
        run=quick_erase,
        safety=Safety.CHANGES_DRIVE,
        confirmation="Erases the CD-RW.",
    ),
    DriveTest(
        key="burn-offset-test-cd",
        group=Group.WRITING,
        name="Write offset test CD",
        description=(
            "Burns EAC's offset test CD with no write offset; Detect read "
            "offset then measures the combined read/write offset."
        ),
        run=burn_offset_test_cd,
        safety=Safety.CHANGES_DRIVE,
        confirmation="Burns the offset test CD onto the blank disc.",
    ),
)
