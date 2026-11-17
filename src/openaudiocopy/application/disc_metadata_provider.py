"""Project disc observations into the existing native metadata review model."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.disc_metadata.cdtext import DiscTextBlock
from openaudiocopy.core.disc_metadata.text_codes import language_name
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import AlbumMetadata, DiscRecord, TrackRecord
from openaudiocopy.metadata.models import LookupResult, MetadataCandidate

from .disc_metadata import DiscMetadata, read_disc_metadata


def _record(
    layout: DiscLayout,
    block: DiscTextBlock | None,
    acquired: DiscMetadata,
) -> tuple[DiscRecord, tuple[str, ...]]:
    fields: dict[int, dict[str, str]] = {}
    if block is not None:
        for field in block.fields:
            fields.setdefault(field.track, {})[field.name] = field.value

    conflicts = []
    for number, name, value in (
        (0, "BARCODE", acquired.catalog.value),
        *((number, "ISRC", result.value) for number, result in acquired.isrcs),
    ):
        if value is None:
            continue
        target = fields.setdefault(number, {})
        if name in target and target[name] != value:
            # Neither source establishes which conflicting identifier is correct.
            target.pop(name)
            scope = "Disc catalog number" if number == 0 else f"Track {number:02d} ISRC"
            conflicts.append(
                f"{scope} differs between CD-Text and subchannel; omitted."
            )
        else:
            target[name] = value

    album_fields = fields.get(0, {})
    album = AlbumMetadata(
        title=album_fields.get("TITLE"),
        artist=album_fields.get("ARTIST"),
        composer=album_fields.get("COMPOSER"),
        comment=album_fields.get("COMMENT"),
        genre=album_fields.get("GENRE"),
        upc=album_fields.get("BARCODE"),
    )
    tracks = tuple(
        TrackRecord(
            number=track.number,
            title=fields.get(track.number, {}).get("TITLE"),
            artist=fields.get(track.number, {}).get("ARTIST"),
            composer=fields.get(track.number, {}).get("COMPOSER"),
            start=track.start,
            duration=SectorCount(
                min(track.end, layout.session_for(track).lead_out) - track.start
            ),
            tags=tuple(
                (key, value)
                for key, value in fields.get(track.number, {}).items()
                if key not in ("TITLE", "ARTIST")
            ),
        )
        for track in layout.tracks
        if track.kind == TrackKind.AUDIO
    )
    last = next(track for track in layout.tracks if track.number == tracks[-1].number)
    record = DiscRecord(
        metadata=album,
        tracks=tracks,
        lead_out=layout.session_for(last).lead_out,
        tags=tuple(
            (k, v) for k, v in album_fields.items() if k not in ("TITLE", "ARTIST")
        ),
    )
    return record, tuple(conflicts)


class DiscMetadataProvider:
    def __init__(self, drive: AudioDrive) -> None:
        self.drive = drive

    def lookup(
        self, layout: DiscLayout, cancel: CancellationToken, *, mode: FetchMode
    ) -> LookupResult:
        if layout != self.drive.layout:
            raise ValueError("The disc changed before its information could be read")
        if not any(t.kind == TrackKind.AUDIO for t in layout.tracks):
            raise ValueError("This disc contains no audio tracks")
        acquired = read_disc_metadata(self.drive, cancel)
        return disc_metadata_candidates(layout, acquired)


def disc_metadata_candidates(
    layout: DiscLayout, acquired: DiscMetadata
) -> LookupResult:
    """Use the same language review for native disc reads and imported packs."""
    if not any(track.kind == TrackKind.AUDIO for track in layout.tracks):
        raise ValueError("This disc contains no audio tracks")

    blocks = acquired.text.value or ()
    candidates = []
    notices = [*acquired.notices, *acquired.text.details]
    for block in blocks or (None,):
        record, conflicts = _record(layout, block, acquired)
        notices.extend(conflicts)
        if (
            record.metadata == AlbumMetadata()
            and not record.tags
            and not any(
                t.title or t.artist or t.composer or t.tags for t in record.tracks
            )
        ):
            continue
        description = "Disc identifiers"
        if block is not None:
            description = language_name(block.language)
        candidates.append(
            MetadataCandidate(record=record, source="CD-Text", description=description)
        )
    return LookupResult(tuple(candidates), "\n".join(dict.fromkeys(notices)))
