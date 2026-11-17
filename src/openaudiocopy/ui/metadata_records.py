"""Map presentation edits to native records and ordered encoding tags."""

from dataclasses import replace

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.encoding import AudioPicture
from openaudiocopy.core.models.tags import edit_tag_fields
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.library.model import AlbumMetadata, Artwork, DiscRecord, TrackRecord
from openaudiocopy.metadata.artwork import inspect_artwork
from openaudiocopy.ui.state import Disc


def _artwork_edit(disc: Disc, cover: bytes) -> tuple[tuple[Artwork, ...], bytes]:
    """Keep native images and return any new front cover separately for validation."""
    front = next((image for image in disc.artwork if image.role == "front"), None)
    if front is not None and front.data == cover:
        return disc.artwork, b""
    retained = tuple(image for image in disc.artwork if image.role != "front")
    return retained, cover


def _artwork(disc: Disc, cover: bytes) -> tuple[Artwork, ...]:
    retained, replacement = _artwork_edit(disc, cover)
    if replacement:
        return (inspect_artwork(replacement), *retained)
    return retained


def pictures_from_disc(disc: Disc, cover: bytes) -> tuple[AudioPicture, ...]:
    """Project all artwork into codec metadata; image inspection stays in the worker."""
    retained, replacement = _artwork_edit(disc, cover)
    images = [(image.data, image.role) for image in retained]
    if replacement:
        images.insert(0, (replacement, "front"))

    roles = {
        "front": (3, "Front cover"),
        "back": (4, "Back cover"),
        "booklet": (5, "Booklet"),
        "other": (0, "Other artwork"),
    }
    counts: dict[str, int] = {}
    pictures = []
    for data, role in images:
        number, description = roles[role]
        count = counts.get(role, 0) + 1
        counts[role] = count
        # Native library images have no descriptions. Give every picture a
        # distinct label so repeated roles also remain representable in ID3.
        if count > 1:
            description = f"{description} {count}"
        pictures.append(AudioPicture(data=data, role=number, description=description))
    return tuple(pictures)


def record_from_disc(disc: Disc, layout: DiscLayout, cover: bytes) -> DiscRecord:
    sources = {t.number: t for t in layout.tracks if t.kind == TrackKind.AUDIO}
    tracks = tuple(
        TrackRecord(
            number=t.number,
            title=t.title,
            artist=t.artist,
            composer=t.composer,
            extended=t.extended,
            start=sources[t.number].start,
            duration=SectorCount(
                min(
                    sources[t.number].end,
                    layout.session_for(sources[t.number]).lead_out,
                )
                - sources[t.number].start
            ),
            tags=edit_tag_fields(t.tags, {"COMPOSER": t.composer}),
        )
        for t in sorted(disc.tracks, key=lambda t: t.number)
    )
    last = sources[tracks[-1].number]
    # The saved record contains audio tracks only. A data track in the same
    # session must not extend its audio TOC beyond the last audio track's end.
    lead_out = min(last.end, layout.session_for(last).lead_out)
    metadata = AlbumMetadata(
        title=disc.title,
        artist=disc.artist,
        performer=disc.performer,
        conductor=disc.conductor,
        ensemble=disc.ensemble,
        publisher=disc.publisher,
        year=disc.year,
        genre=disc.genre,
        composer=disc.composer,
        comment=disc.comment,
        category=disc.category,
        upc=disc.upc,
        extended=disc.extended,
        disc_number=disc.disc_number,
        disc_count=disc.disc_count,
        track_number_start=disc.first_track,
        various_artists=disc.various_artists,
    )
    # The UI needs display values before lookup. They are not supplied metadata.
    unknown = {
        key: None
        for key, value in disc.metadata_defaults.items()
        if getattr(metadata, key) == value
    }
    record = DiscRecord(
        metadata=replace(metadata, **unknown),
        tracks=tracks,
        lead_out=SectorAddress(lead_out),
        identifiers=disc.identifiers,
        tags=edit_tag_fields(
            disc.tags,
            {"GENRE": disc.genre, "COMMENT": disc.comment, "COMPOSER": disc.composer},
        ),
        artwork=_artwork(disc, cover),
    )

    return replace(record, identifier=disc.library_id) if disc.library_id else record
