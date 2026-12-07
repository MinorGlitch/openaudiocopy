"""Gaps/hidden audio: subchannel reads, gap and index detection, HTOA discovery."""

from openaudiocopy.application.hidden_audio import discover_hidden_audio
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.layout.edges import MIN_CD_LBA
from openaudiocopy.core.layout.subchannel import decode_position
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.drive import HardwareDrive

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Status
from .common import audio_tracks

# Raw P-W subchannel bytes per sector.
SUBCHANNEL_BYTES = 96


def read_subchannel(context: CheckContext, cancel: CancellationToken) -> Outcome:
    """Read raw P-W across a track boundary and decode the Q positions."""
    drive = context.require_drive(cancel)
    tracks = audio_tracks(drive.layout)
    count = SectorCount(min(drive.info.max_read_sectors, 24))
    boundary = tracks[1].start if len(tracks) > 1 else tracks[0].start + count
    start = SectorAddress(max(tracks[0].start, boundary - count // 2))

    with drive.inspect(cancel) as session:
        data = session.read_subchannel(start, count, cancel)

    positions = []
    for sector in range(count):
        raw = data[sector * SUBCHANNEL_BYTES : (sector + 1) * SUBCHANNEL_BYTES]
        try:
            position = decode_position(raw)
        except ValueError:
            position = None
        positions.append(position)

    valid = [position for position in positions if position is not None]
    matching = sum(
        1
        for sector, position in enumerate(positions)
        if position is not None and position.absolute == start + sector
    )
    marks = sorted({(position.track, position.index) for position in valid})
    facts = {
        "start": start,
        "sectors": count,
        "valid_positions": len(valid),
        "positions_at_their_sector": matching,
        "track_index_marks": [f"{track:02d}.{index:02d}" for track, index in marks],
    }
    detail = (
        f"{len(valid)} of {count} sectors carry a valid Q position, "
        f"{matching} at their own sector; marks "
        + ", ".join(facts["track_index_marks"])
    )
    if not valid:
        return Outcome(Status.FAILED, detail, facts)
    return Outcome(Status.PASSED, detail, facts)


def layout_facts(layout: DiscLayout) -> list[dict[str, object]]:
    return [
        {
            "number": track.number,
            "pregap_known": track.pregap_known,
            "pregap_sectors": track.start - track.pregap_start,
            "indices": [index.number for index in track.indices],
            "gap_assumed": track.gap_assumed,
        }
        for track in layout.tracks
    ]


def hidden_audio(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    found = discover_hidden_audio(drive, cancel)
    if isinstance(found.drive, HardwareDrive):
        context.use_drive(found.drive)

    first = found.discovery.layout.tracks[0]
    pregap = first.start - first.pregap_start
    facts = {
        "pregap_known": first.pregap_known,
        "pregap_start": first.pregap_start,
        "track_start": first.start,
        "reached_limit": found.discovery.reached_limit,
        "reason": found.discovery.reason,
    }
    if not found.discovery.subchannel and not first.pregap_known:
        raise NotSupported(found.discovery.reason)
    if not first.pregap_known:
        detail = "The first pregap could not be determined"
        if found.discovery.reason:
            detail += f": {found.discovery.reason}"
        return Outcome(Status.FAILED, detail, facts)

    detail = f"Pregap from sector {first.pregap_start} ({pregap} sectors)"
    unchecked = first.pregap_start - MIN_CD_LBA
    if found.discovery.reached_limit:
        detail += ", read back to -150"
    elif first.pregap_start <= 0 and unchecked > 0:
        # The drive refused the sectors before; its reason is the evidence.
        detail += f"; the drive refuses the {unchecked} sectors before it"
        if found.discovery.reason:
            detail += f" ({found.discovery.reason})"
    return Outcome(Status.PASSED, detail, facts)


def detect_gaps(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    result = discover_drive_layout(drive, cancel)
    context.use_drive(drive.with_layout(result.layout))

    facts = {
        "method": result.method,
        "complete": result.complete,
        "tracks": layout_facts(result.layout),
        "issues": [
            f"Track {issue.track_number}: {issue.message}" for issue in result.issues
        ],
    }
    pregaps = sum(
        1
        for track in result.layout.tracks
        if track.pregap_known and track.start > track.pregap_start
    )
    indices = sum(
        1
        for track in result.layout.tracks
        for index in track.indices
        if index.number >= 2
    )
    detail = (
        f"Method {result.method or 'none'}: {pregaps} pregaps, {indices} extra indices"
    )
    if result.issues:
        detail += f"; {len(result.issues)} issue(s)"
        return Outcome(Status.FAILED, detail, facts)
    return Outcome(Status.PASSED, detail, facts)


TESTS = (
    DriveTest(
        key="subchannel",
        group=Group.GAPS,
        name="Read raw subchannel (Q)",
        description="Reads raw P-W across a track boundary and decodes Q positions.",
        run=read_subchannel,
    ),
    DriveTest(
        key="hidden-audio",
        group=Group.GAPS,
        name="Find hidden audio before track 1",
        description="Finds the first pregap, including what lies before sector 0.",
        run=hidden_audio,
    ),
    DriveTest(
        key="detect-gaps",
        group=Group.GAPS,
        name="Detect gaps and indices",
        description="Runs Detect Gaps on every track; nothing is saved.",
        run=detect_gaps,
    ),
)
