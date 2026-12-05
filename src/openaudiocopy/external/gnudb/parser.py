"""Map xmcd fields to native metadata without changing the inserted disc's TOC."""

import re
from dataclasses import dataclass

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.external.http import TransportError
from openaudiocopy.external.json_fields import mbid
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
)

from .protocol import (
    MAX_FIELD_CHARS,
    Match,
    decode_field,
    multiline,
    response_lines,
)


@dataclass(frozen=True, slots=True)
class Entry:
    """One xmcd record: its decoded fields, cover editions and revision."""

    fields: dict[str, str]
    covers: tuple[str, ...]
    # The record's "# Revision:" comment; a record without one is revision 0.
    revision: int = 0


def _entry(lines: list[str]) -> Entry:
    fields: dict[str, str] = {}
    covers = []
    revision = 0
    for line in lines:
        if line.startswith("# Revision:"):
            text = line[len("# Revision:") :].strip()
            if not re.fullmatch(r"[0-9]{1,9}", text):
                raise ValueError("Invalid GNUDB record revision")
            revision = int(text)
        elif line.startswith("# Artid:"):
            identifier = mbid(line[len("# Artid:") :].strip())
            if identifier not in covers:
                covers.append(identifier)
            if len(covers) > 20:
                raise ValueError("GNUDB returned too many cover editions")
        elif line.startswith("#"):
            continue
        elif line:
            key, separator, value = line.partition("=")
            if not separator or not re.fullmatch(r"[A-Z]+[0-9]*", key):
                raise ValueError("Invalid GNUDB metadata field")
            if key not in fields and len(fields) >= 256:
                raise ValueError("GNUDB returned too many metadata fields")
            fields[key] = fields.get(key, "") + value
            if len(fields[key]) > MAX_FIELD_CHARS:
                raise ValueError("GNUDB metadata field exceeds the supported size")

    return Entry(
        fields={key: decode_field(value) for key, value in fields.items()},
        covers=tuple(covers),
        revision=revision,
    )


def _track_metadata(
    fields: dict[str, str], layout: DiscLayout, artist: str, *, various: bool
) -> tuple[TrackRecord, ...]:
    titles = {key for key in fields if key.startswith("TTITLE")}
    if titles != {f"TTITLE{index}" for index in range(len(layout.tracks))}:
        raise ValueError("GNUDB record has an incomplete track mapping")
    for key in fields:
        if key.startswith("EXTT") and key not in {
            f"EXTT{index}" for index in range(len(layout.tracks))
        }:
            raise ValueError("GNUDB record has an invalid track index")

    tracks = []
    for index, source in enumerate(layout.tracks):
        if source.kind != TrackKind.AUDIO:
            continue
        title = fields[f"TTITLE{index}"]
        track_artist = artist
        if various:
            credit, delimiter, track_title = title.partition(" / ")
            if delimiter:
                track_artist, title = credit, track_title
            else:
                track_artist = ""
        tracks.append(
            TrackRecord(
                number=source.number,
                title=title,
                artist=track_artist or None,
                extended=fields.get(f"EXTT{index}"),
                start=source.start,
                duration=SectorCount(
                    min(source.end, layout.session_for(source).lead_out) - source.start
                ),
            )
        )
    if not tracks:
        raise ValueError("Metadata lookup requires audio tracks")
    return tuple(tracks)


def read_entry(data: bytes, match: Match) -> Entry | None:
    """The record a read response holds, or None when GNUDB has no such record."""
    code, header, lines = response_lines(data)
    if code == 401:
        if lines:
            raise ValueError("Unexpected data after absent GNUDB record")
        return None
    if code != 210:
        raise TransportError("GNUDB could not retrieve this record")

    parts = header.split(" ", 2)
    if len(parts) < 2 or (parts[0], parts[1].lower()) != (
        match.category,
        match.identifier,
    ):
        raise ValueError("GNUDB returned a different record")
    entry = _entry(multiline(lines))
    if not entry.fields.get("DTITLE") or not re.fullmatch(
        r"[0-9a-fA-F]{8}(?:,[0-9a-fA-F]{8})*", entry.fields.get("DISCID", "")
    ):
        raise ValueError("GNUDB record lacks its title or disc identifier")
    return entry


def parse_candidate(
    data: bytes, layout: DiscLayout, match: Match
) -> MetadataCandidate | None:
    entry = read_entry(data, match)
    if entry is None:
        return None

    fields, covers = entry.fields, entry.covers

    artist, delimiter, title = fields["DTITLE"].partition(" / ")
    if not delimiter:
        title = artist
    various = artist.casefold() in ("various", "various artists")
    tracks = _track_metadata(fields, layout, artist, various=various)
    audio = [track for track in layout.tracks if track.kind == TrackKind.AUDIO]
    year = fields.get("DYEAR", "")
    genre = fields.get("DGENRE")
    record = DiscRecord(
        metadata=AlbumMetadata(
            title=title,
            artist=artist,
            year=year or None,
            genre=genre,
            category=match.category,
            extended=fields.get("EXTD"),
            various_artists=various,
        ),
        tracks=tracks,
        lead_out=layout.session_for(audio[-1]).lead_out,
        identifiers=(DiscIdentifier("gnudb", f"{match.category}/{match.identifier}"),),
        tags=(("GENRE", genre),) if genre else (),
    )
    return MetadataCandidate(
        record=record,
        source="GNUDB",
        description="" if match.exact else "Inexact disc match",
        release_id=f"{match.category}/{match.identifier}",
        details=ReleaseDetails(date=year, format="CD"),
        artwork_sources=tuple(
            ArtworkSource("coverartarchive", identifier) for identifier in covers
        ),
    )
