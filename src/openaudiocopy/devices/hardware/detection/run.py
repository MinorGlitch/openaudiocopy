"""One cancellable session owns all experiments; incomplete stages stay explicit."""

import hashlib
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.models.drive_speed import SpeedSettings

from ..drive import HardwareDrive
from .c2 import detect_support
from .cache import detect_cache
from .io import InconclusiveDetection, Samples
from .model import (
    CacheDetection,
    DetectionProgress,
    DriveDetection,
    Outcome,
    unknown,
)
from .speeds import find_selectable_speeds
from .stream import detect_stream


def detect(
    drive: HardwareDrive,
    cancel: CancellationToken,
    *,
    clock: Callable[[], float] = time.perf_counter,
    progress: Callable[[DetectionProgress], None] | None = None,
    restore_speed: int | None = None,
) -> DriveDetection:
    cache = CacheDetection(unknown())
    stream = support = unknown()
    with drive.inspect(cancel, clock=clock) as session:
        samples = Samples(
            session, cancel, drive.info.max_read_sectors, clock=clock, progress=progress
        )

        def attempt[T](
            phase: str,
            operation: Callable[[], T],
            fallback: Callable[[str], T],
            *,
            seconds: float = 60,
        ) -> T:
            cancel.check()
            samples.begin(phase, seconds=seconds)
            try:
                return operation()
            except InconclusiveDetection as error:
                return fallback(str(error))
            except DeviceError as error:
                if error.code in (
                    DeviceErrorCode.UNSUPPORTED,
                    DeviceErrorCode.INVALID_RESPONSE,
                ):
                    return fallback(str(error))
                raise

        control = DriveControl(
            session,
            SpeedSettings(requested_kbps=restore_speed),
            lambda _: None,
            clock=clock,
        )
        try:
            # The read tests run in the drive's automatic mode, which the
            # speed probing returns to.
            samples.begin("Preparing read speed")
            selectable_speeds = find_selectable_speeds(control, cancel, clock)

            # Reading around each position takes time on a damaged disc. Its
            # own budget keeps that out of the tests' budgets; a failure here
            # is reported by the first test that needs the positions.
            attempt(
                "Choosing test positions",
                samples.probe_targets,
                lambda _: (),
                seconds=120,
            )
            support = attempt(
                "Testing C2 command support",
                lambda: detect_support(samples),
                unknown,
            )
            cache = attempt(
                "Detecting audio caching",
                lambda: detect_cache(
                    samples, c2_packets=support.outcome == Outcome.YES
                ),
                lambda why: CacheDetection(unknown(why)),
                seconds=180,
            )
            stream = attempt(
                "Comparing read alignment",
                lambda: detect_stream(samples, cache.rule),
                unknown,
            )
            session.check_media(cancel)
        finally:
            restored = control.restore()

        if not restored:
            cache = replace(
                cache,
                caching=replace(
                    cache.caching,
                    reason=cache.caching.reason
                    + " Configured read speed could not be restored.",
                ),
            )

    cancel.check()
    return DriveDetection(
        identity=drive.identity,
        completed_at=datetime.now(UTC).isoformat(),
        media_fingerprint=hashlib.sha256(
            repr(drive.layout.tracks).encode()
        ).hexdigest(),
        cache=cache,
        accurate_stream=stream,
        c2_support=support,
        selectable_speeds=selectable_speeds,
    )
