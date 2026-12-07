"""Metadata: CD-Text, the disc's catalog number (MCN) and the track ISRCs."""

from openaudiocopy.application.disc_metadata import MetadataStatus, read_disc_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.disc_metadata.cdtext import DiscTextBlock
from openaudiocopy.core.disc_metadata.text_codes import language_name

from ..context import CheckContext
from ..model import DriveTest, Group, NotSupported, Outcome, Status

# Results that are the drive's or disc's answer, not a fault of the read.
ANSWERED = (MetadataStatus.READ, MetadataStatus.ABSENT)


def album_title(block: DiscTextBlock) -> str:
    return next(
        (
            field.value
            for field in block.fields
            if field.track == 0 and field.name == "TITLE"
        ),
        "",
    )


def cd_text(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    metadata = read_disc_metadata(drive, cancel, text=True, codes=False)
    result = metadata.text

    blocks = result.value or ()
    facts = {
        "status": result.status.value,
        "details": list(result.details),
        "blocks": [
            {
                "language": language_name(block.language),
                "album": album_title(block),
                "fields": len(block.fields),
            }
            for block in blocks
        ],
    }
    if result.status == MetadataStatus.UNSUPPORTED:
        raise NotSupported(f"CD-Text: {result.status.value}")
    if result.status == MetadataStatus.ABSENT:
        return Outcome(Status.PASSED, "The disc has no CD-Text", facts)
    if result.status != MetadataStatus.READ:
        detail = "; ".join((result.status.value, *result.details))
        return Outcome(Status.FAILED, detail, facts)

    titles = ", ".join(
        f"{language_name(block.language)} {album_title(block)!r}" for block in blocks
    )
    return Outcome(Status.PASSED, f"{len(blocks)} block(s): {titles}", facts)


def disc_codes(context: CheckContext, cancel: CancellationToken) -> Outcome:
    drive = context.require_drive(cancel)
    metadata = read_disc_metadata(drive, cancel, text=False, codes=True)

    isrcs = {number: result for number, result in metadata.isrcs}
    facts = {
        "catalog": metadata.catalog.value,
        "catalog_status": metadata.catalog.status.value,
        "isrcs": {number: result.value for number, result in isrcs.items()},
        "isrc_status": {
            number: result.status.value for number, result in isrcs.items()
        },
    }
    statuses = [metadata.catalog.status, *(result.status for result in isrcs.values())]
    if all(status == MetadataStatus.UNSUPPORTED for status in statuses):
        raise NotSupported("The drive path cannot read the catalog or ISRCs")

    found = sum(1 for result in isrcs.values() if result.status == MetadataStatus.READ)
    catalog = metadata.catalog.value or metadata.catalog.status.value
    detail = f"Catalog: {catalog}; ISRCs on {found} of {len(isrcs)} tracks"
    if any(status not in ANSWERED for status in statuses):
        return Outcome(Status.FAILED, f"{detail}; {' '.join(metadata.notices)}", facts)
    return Outcome(Status.PASSED, detail, facts)


TESTS = (
    DriveTest(
        key="cd-text",
        group=Group.METADATA,
        name="Read CD-Text",
        description="Reads and decodes the disc's CD-Text.",
        run=cd_text,
    ),
    DriveTest(
        key="disc-codes",
        group=Group.METADATA,
        name="Read catalog number and ISRCs",
        description="Reads the disc's MCN and each audio track's ISRC.",
        run=disc_codes,
    ),
)
