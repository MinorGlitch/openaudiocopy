"""Speed: the drive's reported read speed, its selectable speeds and a change.

Changing the speed asks first. Each test that sets a speed returns the drive
to its automatic speed afterwards, as Detect Read Features does.
"""

import time

from openaudiocopy.core.control import CancellationToken, ReadClock
from openaudiocopy.core.devices import DeviceError, SpeedSession
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    DriveSpeed,
    SpeedSettings,
)
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware.detection.speeds import find_selectable_speeds

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Safety, Status
from .common import kbps_label, probe_start

# The speed the change test asks for: low enough for every CD drive.
TEST_KBPS = 4 * CD_RATE_KBPS


def current_speed(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    with drive.open(drive.layout.media_id, cancel=cancel) as session:
        if not isinstance(session, SpeedSession):
            raise NotSupported("This drive path has no speed control")
        speed = session.read_speed(cancel)

    facts = {"current_kbps": speed.current_kbps, "maximum_kbps": speed.maximum_kbps}
    return Outcome(
        Status.PASSED,
        f"Current {kbps_label(speed.current_kbps)}, "
        f"maximum {kbps_label(speed.maximum_kbps)}",
        facts,
    )


def speed_to_restore(before: DriveSpeed) -> int | None:
    """The request that puts the drive back as it was.

    A drive below its maximum was set to that speed; at its maximum it was in
    automatic mode, or as good as, and is returned there.
    """
    if before.current_kbps is None or before.current_kbps == before.maximum_kbps:
        return None
    return before.current_kbps


def selectable_speeds(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    with drive.inspect(cancel) as session:
        before = (
            session.read_speed(cancel) if isinstance(session, SpeedSession) else None
        )
        control = DriveControl(session, SpeedSettings(), context.log, clock=ReadClock())
        try:
            speeds = find_selectable_speeds(control, cancel, time.perf_counter)
        finally:
            restored = control.restore()
            request = speed_to_restore(before) if before is not None else None
            if restored and request is not None and isinstance(session, SpeedSession):
                session.set_read_speed(request, CancellationToken())

    if speeds is None:
        raise NotSupported("The drive's speed could not be set or read back")
    facts = {
        "rates": list(speeds.rates),
        "detail": speeds.detail,
        "restored": restored,
    }
    rates = ", ".join(kbps_label(rate) for rate in speeds.rates) or "none"
    detail = f"Selectable: {rates}"
    if speeds.detail:
        detail += f" ({speeds.detail})"
    if not restored:
        return Outcome(Status.FAILED, f"{detail}; speed not restored", facts)
    return Outcome(Status.PASSED, detail, facts)


def change_speed(context: CheckContext, cancel: CancellationToken) -> Outcome:
    """Set 4x, read, and put the drive back to the speed it had."""
    drive = context.require_drive(cancel)
    count = SectorCount(min(drive.info.max_read_sectors, 27))
    start = probe_start(drive.layout)
    with drive.inspect(cancel) as session:
        if not isinstance(session, SpeedSession):
            raise NotSupported("This drive path has no speed control")
        before = session.read_speed(cancel)
        try:
            session.set_read_speed(TEST_KBPS, cancel)
            during = session.read_speed(cancel)
            session.read(start, count, cancel)
        finally:
            # Restore even after a cancellation.
            restore = CancellationToken()
            session.set_read_speed(speed_to_restore(before), restore)
        try:
            after = session.read_speed(restore)
        except DeviceError as error:
            after = None
            context.log(f"Speed after restoring could not be read: {error}")

    facts = {
        "before_kbps": before.current_kbps,
        "requested_kbps": TEST_KBPS,
        "during_kbps": during.current_kbps,
        "after_kbps": after.current_kbps if after else None,
    }
    detail = (
        f"Before {kbps_label(before.current_kbps)}; asked {kbps_label(TEST_KBPS)}, "
        f"drive reports {kbps_label(during.current_kbps)}; after restoring "
        f"{kbps_label(after.current_kbps if after else None)}"
    )
    return Outcome(Status.PASSED, detail, facts)


TESTS = (
    DriveTest(
        key="current-speed",
        group=Group.SPEED,
        name="Read current speed",
        description="Asks the drive for its current and maximum read speed.",
        run=current_speed,
    ),
    DriveTest(
        key="selectable-speeds",
        group=Group.SPEED,
        name="Find selectable read speeds",
        description="Sets each speed in turn to find those the drive accepts.",
        run=selectable_speeds,
        safety=Safety.CHANGES_DRIVE,
        confirmation="Changes the read speed many times, then sets it back.",
    ),
    DriveTest(
        key="change-speed",
        group=Group.SPEED,
        name="Set read speed and restore",
        description="Sets 4x, reads, and returns the drive to its automatic speed.",
        run=change_speed,
        safety=Safety.CHANGES_DRIVE,
        confirmation="Sets 4x for a short read, then sets the speed back.",
    ),
)
