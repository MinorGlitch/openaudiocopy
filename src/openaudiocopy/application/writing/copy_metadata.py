"""Use the ordinary metadata reader and keep unsupported fields visible."""

from dataclasses import dataclass, replace

from openaudiocopy.application.disc_metadata import (
    DiscMetadata,
    MetadataStatus,
    read_disc_metadata,
)
from openaudiocopy.application.disc_metadata_provider import disc_metadata_candidates
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.models.tags import tag_text
from openaudiocopy.core.writing.model import DiscProject
from openaudiocopy.library.model import DiscRecord

# A field that was read, or that the disc does not carry, needs no attention.
SETTLED = (MetadataStatus.READ, MetadataStatus.ABSENT)

SUPPORTED_TAGS = frozenset(
    (
        "TITLE",
        "ARTIST",
        "ALBUM",
        "ALBUMARTIST",
        "COMPOSER",
        "ISRC",
        "BARCODE",
    )
)


@dataclass(frozen=True, slots=True)
class CopyMetadata:
    record: DiscRecord | None
    # What the drive reported for CD-Text, the catalog number and the ISRCs.
    summary: tuple[str, ...]
    # Text and codes the copy will lack although the disc may carry them.
    warnings: tuple[str, ...]


def _status_lines(acquired: DiscMetadata) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split the read statuses into settled ones and those that need attention."""
    # DiscMetadata.notices has one line each for CD-Text, the catalog number
    # and the ISRCs, in this order, leaving out what was not requested.
    settled = []
    for read in (acquired.text, acquired.catalog):
        if read.status != MetadataStatus.SKIPPED:
            settled.append(read.status in SETTLED)
    if acquired.isrcs:
        settled.append(all(read.status in SETTLED for _, read in acquired.isrcs))

    summary = []
    unsettled = []
    for line, complete in zip(acquired.notices, settled, strict=True):
        if complete:
            summary.append(line)
        else:
            unsettled.append(line)

    return tuple(summary), tuple(unsettled)


def read_copy_metadata(drive: AudioDrive, cancel: CancellationToken) -> CopyMetadata:
    acquired = read_disc_metadata(drive, cancel)
    result = disc_metadata_candidates(drive.layout, acquired)

    summary, unsettled = _status_lines(acquired)
    # Besides the statuses, the reader describes damaged text and identifiers
    # that CD-Text and the subchannel give differently.
    described = result.description.splitlines()
    details = tuple(line for line in described if line not in acquired.notices)
    warnings = [*unsettled, *details]

    if not result.candidates:
        if unsettled:
            warnings.append(
                "Disc metadata could not be read; no text or codes will be written."
            )
        return CopyMetadata(record=None, summary=summary, warnings=tuple(warnings))

    candidate = result.candidates[0]
    if len(result.candidates) > 1:
        warnings.append("Only the first CD-Text language block will be copied.")
    if any(key not in SUPPORTED_TAGS for key, _ in candidate.record.tags) or any(
        key not in SUPPORTED_TAGS
        for track in candidate.record.tracks
        for key, _ in track.tags
    ):
        warnings.append(
            "The recorder supports titles, artists, composers and disc codes only."
        )

    return CopyMetadata(
        record=candidate.record,
        summary=summary,
        warnings=tuple(warnings),
    )


def apply_copy_metadata(project: DiscProject, record: DiscRecord | None) -> DiscProject:
    if record is None:
        return project
    metadata = record.metadata
    by_number = {track.number: track for track in record.tracks}
    tracks = []
    for number, track in enumerate(project.tracks, 1):
        text = by_number.get(number)
        if text is not None:
            track = replace(
                track,
                title=text.title or "",
                performer=text.artist or "",
                composer=text.composer or "",
                isrc=tag_text(text.tags, "ISRC"),
            )
        tracks.append(track)
    return replace(
        project,
        tracks=tuple(tracks),
        title=metadata.title or "",
        performer=metadata.artist or "",
        composer=metadata.composer or "",
        catalog=metadata.upc or tag_text(record.tags, "BARCODE"),
    )
