"""Tray: lock and unlock, eject, close. Each asks before it runs."""

import time

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import TrayLockSession

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Safety, Status

# How long a closed tray may take before the drive reports the disc.
READY_SECONDS = 45


def lock_tray(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    with drive.open(drive.layout.media_id, cancel=cancel) as session:
        if not isinstance(session, TrayLockSession):
            raise NotSupported("This drive path cannot lock the tray")
        session.set_tray_locked(True, cancel)
        try:
            context.log("Tray locked")
            cancel.wait(1)
        finally:
            # Unlock even after a cancellation.
            session.set_tray_locked(False, CancellationToken())
            context.log("Tray unlocked")
    return Outcome(Status.PASSED, "The tray was locked and unlocked")


def eject(context: CheckContext, cancel: CancellationToken) -> Outcome:
    context.hardware.eject(context.identifier, cancel)
    context.forget_disc()
    return Outcome(Status.PASSED, "The drive ejected the disc")


def close_tray(context: CheckContext, cancel: CancellationToken) -> Outcome:
    context.hardware.close_tray(context.identifier, cancel)
    context.log("Tray closed; waiting for the disc")

    started = time.monotonic()
    while time.monotonic() - started < READY_SECONDS:
        if context.load_disc(cancel) is not None:
            seconds = time.monotonic() - started
            return Outcome(
                Status.PASSED,
                f"The tray closed and the disc loaded after {seconds:.0f} s",
                {"seconds_until_loaded": round(seconds, 1)},
            )
        cancel.wait(1)
    return Outcome(
        Status.PASSED,
        f"The tray closed; no audio CD after {READY_SECONDS} s: {context.disc_problem}",
    )


TESTS = (
    DriveTest(
        key="lock-tray",
        group=Group.TRAY,
        name="Lock and unlock the tray",
        description="Locks the tray for a second, as extraction does, then unlocks it.",
        run=lock_tray,
        safety=Safety.CHANGES_DRIVE,
        confirmation="Locks the tray for a second.",
    ),
    DriveTest(
        key="eject",
        group=Group.TRAY,
        name="Eject",
        description="Opens the tray or ejects the disc.",
        run=eject,
        safety=Safety.CHANGES_DRIVE,
        confirmation="Ejects the disc.",
    ),
    DriveTest(
        key="close-tray",
        group=Group.TRAY,
        name="Close the tray",
        description="Closes the tray and waits for the disc to load.",
        run=close_tray,
        safety=Safety.CHANGES_DRIVE,
        confirmation="Closes the tray.",
    ),
)
