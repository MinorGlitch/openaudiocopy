"""Map exact disc-ID matches to native records, checking the medium track mapping."""

from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.tags import tag_text
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.library.model import (
    AlbumMetadata,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)
from openaudiocopy.metadata.models import (
    ArtworkSource,
    MetadataCandidate,
    ReleaseDetails,
    ReleaseLabel,
)

from ..json_fields import document, items, mbid, number, object_value, text
from .disc import audio_toc, disc_id

VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"


def is_various_artists(value: object) -> bool:
    return any(
        object_value(object_value(entry).get("artist", {})).get("id") == VARIOUS_ARTISTS
        for entry in items(value or [], 100)
    )


def credit(value: object) -> str:
    parts = []
    for entry in items(value or [], 100):
        row = object_value(entry)
        artist = object_value(row.get("artist", {}))
        parts.append(
            text(row.get("name") or artist.get("name")) + text(row.get("joinphrase"))
        )
    return "".join(parts)


def parse_candidates(data: bytes, layout: DiscLayout) -> tuple[MetadataCandidate, ...]:
    root = document(data)
    expected = disc_id(layout)
    if root.get("id") != expected:
        raise ValueError("MusicBrainz response refers to a different disc ID")
    sources, lead_out = audio_toc(layout)
    candidates = []
    seen = set()
    for raw_release in items(root.get("releases"), 200):
        release = object_value(raw_release)
        identifier = mbid(release.get("id"))
        title = text(release.get("title"))
        artist = credit(release.get("artist-credit"))
        labels = tuple(
            ReleaseLabel(
                name=text(object_value(entry.get("label") or {}).get("name")),
                catalogue_number=text(entry.get("catalog-number")),
            )
            for entry in (
                object_value(value)
                for value in items(release.get("label-info", []), 100)
            )
        )
        media = [object_value(item) for item in items(release.get("media"), 99)]
        disc_count = max((number(m.get("position"), 99) for m in media), default=1)
        genre_tags = tuple(
            ("GENRE", text(object_value(genre).get("name")))
            for genre in items(release.get("genres", []), 100)
        )
        for medium in media:
            matching = any(
                object_value(disc).get("id") == expected
                for disc in items(medium.get("discs", []), 100)
            )
            if not matching:
                continue
            position = number(medium.get("position"), 99)
            if (identifier, position) in seen:
                continue
            rows = sorted(
                (object_value(t) for t in items(medium.get("tracks"), 99)),
                key=lambda row: number(row.get("position"), 99),
            )
            if len(rows) != len(sources) or [r["position"] for r in rows] != list(
                range(1, len(sources) + 1)
            ):
                raise ValueError("MusicBrainz medium has an incomplete track mapping")
            tracks = []
            for index, (row, source) in enumerate(zip(rows, sources, strict=True)):
                recording = object_value(row.get("recording", {}))
                track_artist = (
                    credit(row.get("artist-credit") or recording.get("artist-credit"))
                    or artist
                )
                tags = ()
                if recording.get("id"):
                    tags = (("MUSICBRAINZ_TRACKID", mbid(recording["id"])),)
                tracks.append(
                    TrackRecord(
                        number=source.number,
                        title=text(row.get("title") or recording.get("title")),
                        artist=track_artist,
                        start=source.start,
                        duration=SectorCount(
                            (
                                sources[index + 1].start
                                if index + 1 < len(sources)
                                else lead_out
                            )
                            - source.start
                        ),
                        tags=tags,
                    )
                )
            record = DiscRecord(
                metadata=AlbumMetadata(
                    title=title,
                    artist=artist,
                    year=text(release.get("date"))[:4],
                    genre=tag_text(genre_tags, "GENRE"),
                    upc=text(release.get("barcode")),
                    disc_number=position,
                    disc_count=disc_count,
                    various_artists=is_various_artists(release.get("artist-credit")),
                ),
                tracks=tuple(tracks),
                lead_out=SectorAddress(lead_out),
                identifiers=(
                    DiscIdentifier("musicbrainz-disc", expected),
                    DiscIdentifier("musicbrainz-release", identifier),
                ),
                tags=genre_tags + (("MUSICBRAINZ_ALBUMID", identifier),),
            )
            candidates.append(
                MetadataCandidate(
                    record=record,
                    source="MusicBrainz",
                    description=text(release.get("disambiguation")),
                    release_id=identifier,
                    artwork_sources=(ArtworkSource("coverartarchive", identifier),),
                    medium=position,
                    details=ReleaseDetails(
                        date=text(release.get("date")),
                        country=text(release.get("country")),
                        labels=labels,
                        format=text(medium.get("format")),
                    ),
                )
            )
            seen.add((identifier, position))
    return tuple(candidates)
