"""Map presentation edits to native records and ordered encoding tags."""

from dataclasses import replace

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.tags import edit_tag_fields
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.library.model import AlbumMetadata, Artwork, DiscRecord, TrackRecord
from openaudiocopy.metadata.artwork import inspect_artwork
from openaudiocopy.ui.state import Disc


def _artwork(disc: Disc, cover: bytes) -> tuple[Artwork, ...]:
    front = next((image for image in disc.artwork if image.role == "front"), None)
    if front is not None and front.data == cover:
        return disc.artwork
    retained = tuple(image for image in disc.artwork if image.role != "front")
    if not cover:
        return retained
    return (inspect_artwork(cover), *retained)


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
    lead_out = layout.session_for(sources[tracks[-1].number]).lead_out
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
