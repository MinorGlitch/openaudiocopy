"""Discovery & media: find the drives, identify one and load its disc."""

from dataclasses import asdict

from openaudiocopy.core.control import CancellationToken

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Skipped, Status
from .common import short_identifier, toc_facts, toc_line


def discover_drives(context: CheckContext, cancel: CancellationToken) -> Outcome:
    listings = context.hardware.discover(cancel)
    drives = [
        {
            "name": listing.info.name,
            "identifier": listing.info.identifier,
            "media_present": listing.media_present,
            "unavailable_reason": listing.unavailable_reason,
        }
        for listing in listings
    ]
    for drive in drives:
        context.log(f"Found {drive['name']} ({short_identifier(drive['identifier'])})")

    chosen = [drive for drive in drives if drive["identifier"] == context.identifier]
    facts = {"drives": drives, "backend": type(context.hardware.backend).__name__}
    if not chosen:
        return Outcome(
            Status.FAILED,
            f"{len(drives)} drive(s) found, but not the chosen drive",
            facts,
        )
    return Outcome(Status.PASSED, f"{len(drives)} drive(s) found", facts)


def identify_drive(context: CheckContext, cancel: CancellationToken) -> Outcome:
    identity = context.hardware.identity(context.identifier, cancel)
    if identity is None:
        raise NotSupported("The drive did not report its model and firmware")

    context.identity = identity
    return Outcome(
        Status.PASSED,
        f"{identity.model}, firmware {identity.firmware}, "
        f"{identity.transport} over {identity.connection}",
        asdict(identity),
    )


def load_disc(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.load_disc(cancel)
    if drive is None:
        raise Skipped(f"No audio CD loaded: {context.disc_problem}")

    info = drive.info
    facts = {
        "toc": toc_facts(drive.layout),
        "max_read_sectors": info.max_read_sectors,
        "adapter_supports_c2": info.supports_c2,
        "adapter_fresh_reads": info.supports_fresh_reads,
    }
    return Outcome(Status.PASSED, toc_line(drive.layout), facts)


def reload_unchanged(context: CheckContext, cancel: CancellationToken) -> Outcome:
    """A second load of the same disc must keep it, not see a new insertion."""
    first = context.require_drive(cancel)
    again = context.hardware.load(context.identifier, cancel, current=first)
    facts = {"same_insertion": again.insertion_generation == first.insertion_generation}
    if again is first:
        return Outcome(Status.PASSED, "The drive reports the same disc", facts)
    if again.layout.toc_hash != first.layout.toc_hash:
        return Outcome(Status.FAILED, "The TOC changed between two loads", facts)

    context.forget_disc()
    return Outcome(
        Status.FAILED,
        "The same disc loaded as a new insertion; the drive's media status "
        "changed without a disc change",
        facts,
    )


TESTS = (
    DriveTest(
        key="discover",
        group=Group.DISCOVERY,
        name="Discover drives",
        description="Lists the optical drives the system reports, with disc presence.",
        run=discover_drives,
    ),
    DriveTest(
        key="identity",
        group=Group.DISCOVERY,
        name="Drive identity",
        description="Reads model, firmware, read path and connection without a disc.",
        run=identify_drive,
    ),
    DriveTest(
        key="load-disc",
        group=Group.DISCOVERY,
        name="Load disc and TOC",
        description="Loads the audio CD and decodes its full TOC.",
        run=load_disc,
    ),
    DriveTest(
        key="reload",
        group=Group.DISCOVERY,
        name="Reload unchanged disc",
        description="Loads again and checks the drive reports the same insertion.",
        run=reload_unchanged,
    ),
)
