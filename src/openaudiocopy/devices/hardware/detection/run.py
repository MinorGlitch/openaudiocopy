"""One cancellable session owns all experiments; incomplete stages stay explicit."""

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from openaudiocopy.core.control import CancellationToken, ReadClock
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, EdgeReadSession
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.layout.edges import edge_regions
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.read_command import ReadMethod
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..drive import HardwareDrive
from ..session import HardwareSession
from .c2 import detect_support
from .cache import detect_cache
from .io import InconclusiveDetection, Samples
from .model import (
    CacheDetection,
    DetectionProgress,
    DriveDetection,
    Finding,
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
    vendor: bool = False,
) -> DriveDetection:
    """Detect the drive's read features; with `vendor`, also try D8 past the
    lead-out when the drive's own command cannot read there."""
    cache = CacheDetection(unknown())
    stream = support = overread = unknown()
    lead_out_method: ReadMethod | None = None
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
            clock=ReadClock(clock),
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
                lambda: detect_stream(samples, cache),
                unknown,
            )
            overread = attempt(
                "Reading into lead-in and lead-out",
                lambda: detect_overread(session, drive.layout, cancel),
                unknown,
                seconds=30,
            )
            if vendor and overread.outcome == Outcome.NO:
                lead_out_method = vendor_lead_out(session, drive.layout, cancel)
                if lead_out_method is not None:
                    overread = detect_overread(session, drive.layout, cancel)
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
        overread=overread,
        lead_out_method=lead_out_method,
    )


# As EAC does: from two sectors before the disc's start, and three past its end.
LEAD_IN_START = -2
LEAD_IN_SECTORS = 20
LEAD_OUT_BEFORE = 2
LEAD_OUT_SECTORS = 5


def detect_overread(
    session: object, layout: DiscLayout, cancel: CancellationToken
) -> Finding:
    """Read a little into the lead-in and the lead-out.

    Each edge with audio next to it is tested. A drive that reads every tested
    edge can overread; one that refuses either cannot. A disc whose audio
    touches neither edge decides nothing.
    """
    if not isinstance(session, EdgeReadSession):
        return Finding(Outcome.NO, "This drive path cannot read outside the tracks.")

    regions = edge_regions(layout)
    edges = []
    if regions and regions[0][0] < 0:
        edges.append(("lead-in", LEAD_IN_START, LEAD_IN_SECTORS))
    if regions and regions[-1][1] > layout.lead_out:
        edges.append(("lead-out", layout.lead_out - LEAD_OUT_BEFORE, LEAD_OUT_SECTORS))
    if not edges:
        return unknown("This disc has no audio next to the lead-in or lead-out.")

    for name, start, count in edges:
        failure = _edge_failure(session, name, start, count, cancel)
        if failure is not None:
            return Finding(Outcome.NO, failure, 1)
    names = " and the ".join(name for name, _start, _count in edges)
    return Finding(Outcome.YES, f"The drive read into the {names}.", len(edges))


def _edge_failure(
    session: EdgeReadSession,
    name: str,
    start: int,
    count: int,
    cancel: CancellationToken,
) -> str | None:
    """Why the drive did not read this edge, or None when it did."""
    cancel.check()
    try:
        block = session.read_edge(SectorAddress(start), SectorCount(count), cancel)
    except DeviceError as error:
        if error.code in (DeviceErrorCode.MEDIA_CHANGED, DeviceErrorCode.NO_MEDIA):
            raise
        return f"The drive did not read into the {name}: {error}"
    if len(block.pcm) != count * 2352:
        return f"The drive returned too little audio from the {name}."
    return None


@dataclass(frozen=True, slots=True)
class EdgeReads:
    """Whether the drive read into each edge of the disc."""

    lead_in: bool
    lead_out: bool

    @property
    def text(self) -> str:
        """EAC's Overread line in its offset detection."""
        if self.lead_in and self.lead_out:
            return "Lead In & Lead Out"
        if self.lead_in:
            return "Only Lead In"
        if self.lead_out:
            return "Only Lead Out"
        return "None"

    def covers(self, offset: int) -> bool:
        """The edge a read offset moves past is readable, as EAC's Apply asks.

        A negative offset reads earlier samples, into the lead-in; a positive
        one reads later samples, into the lead-out.
        """
        return (self.lead_in and offset < 0) or (self.lead_out and offset > 0)


def read_edges(
    session: object, layout: DiscLayout, cancel: CancellationToken
) -> EdgeReads:
    """EAC's overread check in its offset detection: both edges, always."""
    if not isinstance(session, EdgeReadSession):
        return EdgeReads(lead_in=False, lead_out=False)
    lead_in = _edge_failure(session, "lead-in", LEAD_IN_START, LEAD_IN_SECTORS, cancel)
    lead_out = _edge_failure(
        session,
        "lead-out",
        layout.lead_out - LEAD_OUT_BEFORE,
        LEAD_OUT_SECTORS,
        cancel,
    )
    return EdgeReads(lead_in=lead_in is None, lead_out=lead_out is None)


def vendor_lead_out(
    session: HardwareSession, layout: DiscLayout, cancel: CancellationToken
) -> ReadMethod | None:
    """Whether D8 reads past the lead-out where the drive's command could not.

    Plextor-type drives overread the lead-out only with their vendor read. On
    success the session keeps D8 for the lead-out, so the overread test that
    follows sees what a rip would read; otherwise it returns to its method.
    """
    if not any(last > layout.lead_out for _first, last in edge_regions(layout)):
        return None

    start = SectorAddress(layout.lead_out - LEAD_OUT_BEFORE)
    session.use_lead_out_method(ReadMethod.D8)
    try:
        session.read_edge(start, SectorCount(LEAD_OUT_SECTORS), cancel)
    except DeviceError as error:
        if error.code in (DeviceErrorCode.MEDIA_CHANGED, DeviceErrorCode.NO_MEDIA):
            raise
        session.use_lead_out_method(None)
        return None
    return ReadMethod.D8
