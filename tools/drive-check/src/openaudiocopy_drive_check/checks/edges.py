"""Edges/overread: reads before sector zero and past the lead-out.

The reads go through the session's edge reads, which try READ CD's block and
MSF forms where the drive refuses one. They reach as far as the loaded layout
allows: 75 sectors before the first track's known start (back to sector -150),
and 75 past the lead-out.
"""

from dataclasses import dataclass

from openaudiocopy.application.hidden_audio import discover_hidden_audio
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, EdgeReadSession
from openaudiocopy.core.layout.edges import edge_regions
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.detection.model import Outcome as DetectionOutcome
from openaudiocopy.devices.hardware.detection.run import detect_overread
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.read_commands import Addressing
from openaudiocopy.devices.hardware.session import HardwareSession

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Skipped, Status
from .common import is_silent

# Sectors per edge command; a refused command is retried sector by sector.
STEP_SECTORS = 15


@dataclass(frozen=True, slots=True)
class EdgeReach:
    """How far outward from the audio the drive read."""

    sectors: int
    audible: int
    # The refusal that ended reading, or empty when every sector was read.
    stopped: str


def read_outward(
    session: EdgeReadSession,
    origin: int,
    limit: int,
    cancel: CancellationToken,
) -> EdgeReach:
    """Read from `origin` toward `limit` until the drive refuses a sector.

    Before sector 0 the reads go backward from 0, past the lead-out forward
    from it, so the result is the exact extent the drive reads next to the
    audio.
    """
    direction = 1 if limit > origin else -1
    total = abs(limit - origin)
    sectors = 0
    audible = 0

    def read(done: int, count: int) -> bool:
        """Read `count` sectors after the first `done`; whether they held audio."""
        start = origin + done if direction > 0 else origin - done - count
        block = session.read_edge(SectorAddress(start), SectorCount(count), cancel)
        return not is_silent(block)

    while sectors < total:
        cancel.check()
        count = min(STEP_SECTORS, total - sectors)
        try:
            heard = read(sectors, count)
        except DeviceError as error:
            if error.code in (DeviceErrorCode.MEDIA_CHANGED, DeviceErrorCode.NO_MEDIA):
                raise
        else:
            sectors += count
            audible += count if heard else 0
            continue

        # Find the exact sector the drive refuses within the failed command.
        for _ in range(count):
            cancel.check()
            try:
                heard = read(sectors, 1)
            except DeviceError as error:
                if error.code in (
                    DeviceErrorCode.MEDIA_CHANGED,
                    DeviceErrorCode.NO_MEDIA,
                ):
                    raise
                position = origin + sectors if direction > 0 else origin - sectors - 1
                return EdgeReach(sectors, audible, f"sector {position}: {error}")
            sectors += 1
            audible += 1 if heard else 0
    return EdgeReach(sectors, audible, "")


def form_name(session: object, *, before_zero: bool) -> str:
    """The READ CD form the drive answered at an edge, where the path tells."""
    if not isinstance(session, HardwareSession):
        return ""
    forms = session.edge_forms()
    form = forms.before_zero if before_zero else forms.from_zero
    if form is None:
        return ""
    return "READ CD MSF" if form == Addressing.MSF else "READ CD"


def before_zero(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    layout = drive.layout
    if layout.tracks[0].kind != TrackKind.AUDIO:
        raise NotSupported("The first track is a data track")

    regions = edge_regions(layout)
    if regions[0][0] >= 0:
        # The TOC places the first track after sector 0. Its pregap, found as
        # the application finds hidden audio, says how far back to read.
        context.log("Finding the first pregap before reading before sector 0")
        found = discover_hidden_audio(drive, cancel)
        if isinstance(found.drive, HardwareDrive):
            drive = found.drive
            context.use_drive(drive)
        layout = drive.layout
        regions = edge_regions(layout)
    lowest = regions[0][0]
    if lowest >= 0:
        raise Skipped(
            f"The first track's pregap starts at sector "
            f"{layout.tracks[0].pregap_start}; nothing lies before sector 0 to read"
        )

    with drive.inspect(cancel) as session:
        if not isinstance(session, EdgeReadSession):
            raise NotSupported("This drive path cannot read outside the tracks")
        reach = read_outward(session, 0, lowest, cancel)
        form = form_name(session, before_zero=True)

    facts = {
        "lowest_known": lowest,
        "sectors_read": reach.sectors,
        "sectors_with_audio": reach.audible,
        "stopped": reach.stopped,
    }
    if reach.sectors == 0:
        raise NotSupported(f"Nothing read before sector 0; refused {reach.stopped}")

    detail = f"Read back to sector {-reach.sectors} ({reach.sectors} of {-lowest})"
    facts["form"] = form
    if form:
        detail += f" with {form}"
    if reach.audible:
        detail += f"; {reach.audible} sectors hold audio"
    if reach.stopped:
        detail += f"; refused {reach.stopped}"
    return Outcome(Status.PASSED, detail, facts)


def past_lead_out(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    layout = drive.layout
    regions = edge_regions(layout)
    highest = regions[-1][1]
    if highest <= layout.lead_out:
        raise NotSupported("The last track is not audio; nothing to overread")

    with drive.inspect(cancel) as session:
        if not isinstance(session, EdgeReadSession):
            raise NotSupported("This drive path cannot read outside the tracks")
        reach = read_outward(session, layout.lead_out, highest, cancel)
        form = form_name(session, before_zero=False)

    wanted = highest - layout.lead_out
    facts = {
        "lead_out": layout.lead_out,
        "sectors_read": reach.sectors,
        "stopped": reach.stopped,
    }
    if reach.sectors == 0:
        raise NotSupported(f"Nothing read past the lead-out; refused {reach.stopped}")

    detail = (
        f"Read {reach.sectors} of {wanted} sectors past the lead-out at "
        f"{layout.lead_out}"
    )
    facts["form"] = form
    if form:
        detail += f" with {form}"
    if reach.stopped:
        detail += f"; refused {reach.stopped}"
    return Outcome(Status.PASSED, detail, facts)


def overread(context: CheckContext, cancel: CancellationToken) -> Outcome:
    """Detect Read Features' overread test on its own."""
    drive = context.require_drive(cancel)
    with drive.inspect(cancel) as session:
        finding = detect_overread(session, drive.layout, cancel)

    facts = {"outcome": finding.outcome.value, "reason": finding.reason}
    if finding.outcome == DetectionOutcome.YES:
        return Outcome(Status.PASSED, finding.reason, facts)
    if finding.outcome == DetectionOutcome.NO:
        return Outcome(Status.NOT_SUPPORTED, finding.reason, facts)
    return Outcome(Status.SKIPPED, finding.reason, facts)


TESTS = (
    DriveTest(
        key="before-zero",
        group=Group.EDGES,
        name="Read before sector 0",
        description="Reads the first pregap before sector 0, as far as is known.",
        run=before_zero,
    ),
    DriveTest(
        key="past-lead-out",
        group=Group.EDGES,
        name="Read past the lead-out",
        description="Reads up to 75 sectors past the lead-out.",
        run=past_lead_out,
    ),
    DriveTest(
        key="overread",
        group=Group.EDGES,
        name="Detect overreading",
        description="Detect Read Features' test of reading into lead-in and lead-out.",
        run=overread,
    ),
)
