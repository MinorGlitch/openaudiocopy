"""Use the ordinary metadata reader and keep unsupported fields visible."""

from dataclasses import replace

from openaudiocopy.application.disc_metadata_provider import DiscMetadataProvider
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.models.tags import tag_text
from openaudiocopy.core.writing.model import DiscProject
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import DiscRecord


def read_copy_metadata(
    drive: AudioDrive, cancel: CancellationToken
) -> tuple[DiscRecord | None, tuple[str, ...]]:
    result = DiscMetadataProvider(drive).lookup(
        drive.layout, cancel, mode=FetchMode.OFFLINE
    )
    if not result.candidates:
        return None, (
            "Disc metadata could not be read; no text or codes will be written.",
        )
    candidate = result.candidates[0]
    warnings = result.description.splitlines()
    if len(result.candidates) > 1:
        warnings.append("Only the first CD-Text language block will be copied.")
    supported = {
        "TITLE",
        "ARTIST",
        "ALBUM",
        "ALBUMARTIST",
        "COMPOSER",
        "ISRC",
        "BARCODE",
    }
    if any(key not in supported for key, _ in candidate.record.tags) or any(
        key not in supported
        for track in candidate.record.tracks
        for key, _ in track.tags
    ):
        warnings.append(
            "The recorder supports titles, artists, composers and disc codes only."
        )
    return candidate.record, tuple(warnings)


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
