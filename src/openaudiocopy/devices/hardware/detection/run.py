"""One cancellable session owns all experiments; incomplete stages stay explicit."""

import hashlib
import time
from collections.abc import Callable
from datetime import UTC, datetime

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from ..drive import HardwareDrive
from .c2 import detect_reliability, detect_support
from .cache import detect_cache
from .io import InconclusiveDetection, Samples
from .model import CacheDetection, DriveDetection, Finding, Outcome, unknown
from .stream import detect_stream


def detect(
    drive: HardwareDrive,
    cancel: CancellationToken,
    *,
    clock: Callable[[], float] = time.perf_counter,
    progress: Callable[[str], None] = lambda _phase: None,
) -> DriveDetection:
    cache = CacheDetection(unknown())
    stream = support = reliable = unknown()
    c2_cache = CacheDetection(unknown())
    with drive.inspect(cancel, clock=clock) as session:
        samples = Samples(session, cancel, drive.info.max_read_sectors)

        def attempt[T](
            phase: str, operation: Callable[[], T], fallback: Callable[[str], T]
        ) -> T:
            cancel.check()
            progress(phase)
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

        cache = attempt(
            "Detecting audio caching",
            lambda: detect_cache(samples),
            lambda why: CacheDetection(unknown(why)),
        )
        stream = attempt(
            "Comparing read alignment",
            lambda: detect_stream(samples, cache.rule),
            unknown,
        )
        support = attempt(
            "Testing C2 command support", lambda: detect_support(samples), unknown
        )
        if support.outcome == Outcome.YES:
            c2_cache = attempt(
                "Detecting caching with C2",
                lambda: detect_cache(samples, c2=True),
                lambda why: CacheDetection(unknown(why)),
            )
            reliable = attempt(
                "Comparing C2 flags with audio",
                lambda: detect_reliability(samples, cache.rule, c2_cache.rule),
                unknown,
            )
        else:
            reliable = Finding(Outcome.INCONCLUSIVE, "Working C2 reads are required")
        session.check_media(cancel)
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
    )
