"""AccurateRip album JSON mapped to native metadata without changing the TOC."""

import re

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.tags import TagValues, tag_text
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.library.model import (
    AlbumMetadata,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)
from openaudiocopy.metadata.models import (
    CoverChoice,
    MetadataCandidate,
    ReleaseDetails,
    ReleaseLabel,
)

from ..json_fields import document, items, object_value, text

MAX_METADATA_BYTES = 1024 * 1024
ARTWORK_URL = re.compile(r"http://meta\.accuraterip\.com/albumart/[0-9A-Fa-f]{1,128}")


def metadata_disc_id(layout: DiscLayout) -> str:
    identifier = disc_id(layout)
    return (
        f"{identifier.tracks:03d}-{identifier.id1:08x}-"
        f"{identifier.id2:08x}-{identifier.cddb:08x}"
    )


def artwork_url(value: str) -> str:
    if ARTWORK_URL.fullmatch(value) is None:
        raise ValueError("Invalid AccurateRip cover artwork address")
    return value


def _values(value: object, name: str) -> TagValues:
    # The service uses CR separators for names and genres. The original client
    # joins these for display; native tags retain each value separately.
    return tuple(
        (name, part.strip())
        for part in text(value).replace("\n", "").split("\r")
        if part.strip()
    )


def _identifier(value: object) -> str:
    result = text(value)
    if result and re.fullmatch(r"[0-9]{1,24}", result) is None:
        raise ValueError("Invalid AccurateRip metadata identifier")
    return result


def _track_number(value: object) -> int:
    result = text(value)
    if re.fullmatch(r"[1-9][0-9]?", result) is None:
        raise ValueError("Invalid AccurateRip metadata track number")
    return int(result)


def parse_candidates(data: bytes, layout: DiscLayout) -> tuple[MetadataCandidate, ...]:
    if len(data) > MAX_METADATA_BYTES:
        raise ValueError("AccurateRip metadata response is too large")

    expected = metadata_disc_id(layout)
    root = document(data)
    sources = tuple(track for track in layout.tracks if track.kind == TrackKind.AUDIO)
    rows = {}
    for entry in items(root.get("tracks"), 99):
        row = object_value(entry)
        number = _track_number(row.get("TrackNumber"))
        if number in rows:
            raise ValueError("AccurateRip metadata repeats a track number")
        rows[number] = row
    if set(rows) != {track.number for track in sources}:
        raise ValueError("AccurateRip metadata has an incomplete track mapping")

    album_artists = _values(root.get("Artist"), "ALBUMARTIST")
    genres = _values(root.get("Genre"), "GENRE")
    labels = _values(root.get("Label"), "LABEL")
    catalogues = _values(root.get("CatalogNum"), "CATALOGNUMBER")
    tags = (
        album_artists
        + genres
        + labels
        + catalogues
        + _values(root.get("Styles"), "STYLE")
    )
    tracks = []
    for source in sources:
        row = rows[source.number]
        artists = _values(row.get("Artist"), "ARTIST")
        if not artists:
            artists = tuple(("ARTIST", value) for _, value in album_artists)
        composers = _values(row.get("Composers"), "COMPOSER")
        track_tags = artists + composers + _values(row.get("Conductors"), "CONDUCTOR")
        isrc = text(row.get("ISRC"))
        if isrc:
            track_tags += (("ISRC", isrc),)

        tracks.append(
            TrackRecord(
                number=source.number,
                title=text(row.get("Title")),
                artist=tag_text(artists, "ARTIST"),
                composer=tag_text(composers, "COMPOSER"),
                start=source.start,
                duration=SectorCount(
                    min(source.end, layout.session_for(source).lead_out) - source.start
                ),
                tags=track_tags,
            )
        )

    identifiers = [DiscIdentifier("accuraterip-disc", expected)]
    for field, scheme in (
        ("_tocid", "accuraterip-metadata-toc"),
        ("_albumid", "accuraterip-metadata-album"),
    ):
        identifier = _identifier(root.get(field))
        if identifier:
            identifiers.append(DiscIdentifier(scheme, identifier))

    cover = text(root.get("_arturl"))
    covers = ()
    if cover:
        covers = (
            CoverChoice(
                release_id="",
                identifier=artwork_url(cover),
                label="Front cover",
                role="front",
                provider="accuraterip",
            ),
        )
    record = DiscRecord(
        metadata=AlbumMetadata(
            title=text(root.get("Album")),
            artist=tag_text(album_artists, "ALBUMARTIST"),
            publisher=tag_text(labels, "LABEL"),
            year=text(root.get("Year")),
            genre=tag_text(genres, "GENRE"),
            upc=text(root.get("UPC")),
        ),
        tracks=tuple(tracks),
        lead_out=layout.session_for(sources[-1]).lead_out,
        identifiers=tuple(identifiers),
        tags=tags,
    )
    return (
        MetadataCandidate(
            record=record,
            source="AccurateRip metadata",
            description="",
            covers=covers,
            details=ReleaseDetails(
                date=text(root.get("Year")),
                labels=(
                    ReleaseLabel(
                        name=tag_text(labels, "LABEL"),
                        catalogue_number=tag_text(catalogues, "CATALOGNUMBER"),
                    ),
                ),
                format="CD",
            ),
        ),
    )
