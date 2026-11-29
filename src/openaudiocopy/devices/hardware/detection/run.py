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
from .c2 import detect_reliability, detect_support
from .io import InconclusiveDetection, Samples
from .model import (
    CacheDetection,
    DetectionProgress,
    DriveDetection,
    Finding,
    Outcome,
    unknown,
)
from .speeds import detect_cache_at_current_speed, prepare_speeds, validate_cache_speeds
from .stream import detect_stream
from .timing import compare_read_formats


def detect(
    drive: HardwareDrive,
    cancel: CancellationToken,
    *,
    clock: Callable[[], float] = time.perf_counter,
    progress: Callable[[DetectionProgress], None] | None = None,
    restore_speed: int | None = None,
) -> DriveDetection:
    cache = CacheDetection(unknown())
    stream = support = reliable = unknown()
    c2_cache = CacheDetection(unknown())
    read_timings = None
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
            samples.begin("Preparing read speed")
            speeds = prepare_speeds(control, cancel, clock)
            cache_seconds = 180
            support = attempt(
                "Testing C2 command support",
                lambda: detect_support(samples),
                unknown,
            )
            cache = attempt(
                "Detecting audio caching",
                lambda: detect_cache_at_current_speed(samples, speeds),
                lambda why: CacheDetection(unknown(why)),
                seconds=cache_seconds,
            )
            stream = attempt(
                "Comparing read alignment",
                lambda: detect_stream(samples, cache.rule),
                unknown,
            )
            if support.outcome == Outcome.YES:
                c2_cache = attempt(
                    "Detecting caching with C2",
                    lambda: detect_cache_at_current_speed(samples, speeds, c2=True),
                    lambda why: CacheDetection(unknown(why)),
                    seconds=cache_seconds,
                )
                reliable = attempt(
                    "Comparing C2 flags with audio",
                    lambda: detect_reliability(samples, cache.rule, c2_cache.rule),
                    unknown,
                )
            else:
                reliable = Finding(
                    Outcome.INCONCLUSIVE, "Working C2 reads are required"
                )
            # Numeric speed exploration is optional. It must not precede the
            # basic PCM/C2 acquisition and reliability measurements.
            if speeds.rates:
                samples.begin(
                    "Testing audio cache at additional speeds",
                    seconds=180,
                )
                cache = validate_cache_speeds(samples, control, speeds, cache)
                if c2_cache.rule is not None:
                    samples.begin("Testing C2 cache at additional speeds", seconds=180)
                    c2_cache = validate_cache_speeds(
                        samples, control, speeds, c2_cache, c2=True
                    )
            if (
                cache.rule is not None
                and c2_cache.rule is not None
                and reliable.outcome != Outcome.NO
            ):
                read_timings = attempt(
                    "Comparing PCM and C2 read costs",
                    lambda: compare_read_formats(
                        samples, control, cache.rule, c2_cache.rule
                    ),
                    lambda _: None,
                    seconds=180,
                )
            session.check_media(cancel)
        finally:
            changes_before_restore = len(control.changes)
            restored = control.restore()
        if not speeds.automatic and len(control.changes) != changes_before_restore:
            # A cleanup command after the measurements may have changed the
            # only mode tested, even if it timed out or could not be confirmed.
            reason = "Speed restoration may have changed the mode used for cache tests"
            cache = CacheDetection(unknown(reason))
            c2_cache = CacheDetection(unknown(reason))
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
        c2_reliable=reliable,
        c2_cache=c2_cache,
        read_timings=read_timings,
    )
