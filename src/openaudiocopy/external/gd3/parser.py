"""GD3 SOAP records mapped to native metadata without replacing disc geometry."""

import base64
import binascii
from dataclasses import dataclass, replace
from xml.etree import ElementTree as ET

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.tags import TagValues, tag_text
from openaudiocopy.library.model import (
    AlbumMetadata,
    Artwork,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)
from openaudiocopy.metadata.artwork import MAX_ARTWORK_BYTES, inspect_artwork
from openaudiocopy.metadata.models import (
    MetadataCandidate,
    ReleaseDetails,
    ReleaseLabel,
)

from .soap import NAMESPACE, child, integer, is_nil, result, text

MAX_MATCHES = 200


@dataclass(frozen=True, slots=True)
class AlbumMatch:
    album_code: int
    request_id: int
    candidate: MetadataCandidate


def disc_toc(layout: DiscLayout) -> str:
    if not any(track.kind == TrackKind.AUDIO for track in layout.tracks):
        raise ValueError("GD3 lookup requires audio tracks")
    return " ".join(
        str(position + 150)
        for position in (
            *(track.start for track in layout.tracks),
            layout.lead_out,
        )
    )


def _base_record(layout: DiscLayout) -> DiscRecord:
    audio = tuple(track for track in layout.tracks if track.kind == TrackKind.AUDIO)
    if not audio:
        raise ValueError("GD3 lookup requires audio tracks")
    return DiscRecord(
        tracks=tuple(
            TrackRecord(number=track.number, start=track.start, duration=track.sectors)
            for track in audio
        ),
        lead_out=layout.session_for(audio[-1]).lead_out,
    )


def parse_matches(data: bytes, layout: DiscLayout) -> tuple[AlbumMatch, ...]:
    container, request_id = result(data, "MatchCDID")
    if container is None:
        return ()
    rows = container.findall(f"{{{NAMESPACE}}}AlbumCode")
    if len(rows) > MAX_MATCHES or len(rows) != len(container):
        raise ValueError("GD3 returned too many or invalid album matches")
    base = _base_record(layout)
    matches = []
    seen = set()
    descriptions = {
        1: "Exact disc match",
        2: "Approximate disc match",
        3: "Exact disc match",
        4: "Approximate disc match",
        5: "User-submitted metadata",
        6: "Your submitted metadata",
    }
    for row in rows:
        if is_nil(row):
            continue
        match_type = integer(row, "MatchType")
        if match_type == 0:
            continue
        if match_type not in descriptions:
            raise ValueError("GD3 returned an unknown match type")
        album_code = integer(row, "AlbumCode", minimum=1)
        if album_code in seen:
            continue
        seen.add(album_code)
        row_request = request_id
        if child(row, "RequestID") is not None:
            row_request = integer(row, "RequestID") or request_id
        record = replace(
            base,
            metadata=AlbumMetadata(
                title=text(row, "Album"), artist=text(row, "Artist")
            ),
            identifiers=(DiscIdentifier("gd3-album", str(album_code)),),
        )
        matches.append(
            AlbumMatch(
                album_code=album_code,
                request_id=row_request,
                candidate=MetadataCandidate(
                    record=record,
                    source="GD3",
                    description=descriptions[match_type],
                    release_id=str(album_code),
                    requires_details=True,
                ),
            )
        )
    return tuple(matches)


def _tags(parent: ET.Element, fields: tuple[tuple[str, str], ...]) -> TagValues:
    return tuple(
        (tag, value) for field, tag in fields if (value := text(parent, field))
    )


def _soloists(row: ET.Element) -> TagValues:
    collection = child(row, "SoloistsColl")
    if collection is not None and len(collection):
        if len(collection) > 100:
            raise ValueError("GD3 returned too many soloists")
        values = []
        for soloist in collection:
            if soloist.tag != f"{{{NAMESPACE}}}Soloist":
                raise ValueError("GD3 returned invalid soloists")
            if is_nil(soloist):
                continue
            values.extend(
                _tags(
                    soloist,
                    (("SoloistName", "SOLOIST"), ("SoloistNameSort", "SOLOISTSORT")),
                )
            )
        if values:
            return tuple(values)

    collection = child(row, "Soloists")
    if collection is None:
        return ()
    if len(collection) > 100:
        raise ValueError("GD3 returned too many soloists")
    values = []
    for soloist in collection:
        if soloist.tag != f"{{{NAMESPACE}}}string":
            raise ValueError("GD3 returned invalid soloists")
        if is_nil(soloist):
            continue
        value = soloist.text or ""
        if len(soloist) or len(value) > 4096:
            raise ValueError("GD3 returned invalid soloists")
        if value:
            values.append(("SOLOIST", value))
    return tuple(values)


def _track(source: TrackRecord, row: ET.Element) -> TrackRecord:
    tags = _tags(
        row,
        (
            ("ComposerNameSort", "COMPOSERSORT"),
            ("ConductorName", "CONDUCTOR"),
            ("ConductorNameSort", "CONDUCTORSORT"),
            ("Orchestra", "ENSEMBLE"),
            ("Chorus", "CHOIR"),
        ),
    ) + _soloists(row)
    return replace(
        source,
        title=text(row, "TrackName"),
        artist=text(row, "TrackArtist"),
        composer=text(row, "ComposerName"),
        tags=tags,
    )


def _artwork(album: ET.Element) -> tuple[Artwork, ...]:
    image = child(album, "AlbumImage")
    if image is None or not image.text:
        return ()
    # XML base64 allows whitespace, but bound the original string before making
    # another copy. The HTTP response has a separate total-size limit.
    if len(image.text) > (MAX_ARTWORK_BYTES + 2) // 3 * 4 + 65536:
        raise ValueError("GD3 cover artwork exceeds the supported size")
    encoded = "".join(image.text.split())
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("GD3 returned invalid cover artwork") from error
    return (inspect_artwork(decoded),)


def parse_album(
    data: bytes,
    match: AlbumMatch,
    layout: DiscLayout,
) -> MetadataCandidate:
    album, _ = result(data, "RetrieveAlbum")
    if album is None:
        raise ValueError("GD3 returned no album details")
    # The live service can leave AlbumCode at its default zero. AlbumID is a
    # separate internal identifier, so keep the selected request code as identity.
    returned_code = integer(album, "AlbumCode")
    if returned_code not in (0, match.album_code):
        raise ValueError("GD3 returned a different album")
    collection = child(album, "trackMeta")
    if collection is None or len(collection) > 200:
        raise ValueError("GD3 returned an incomplete track listing")
    rows = {}
    for row in collection:
        if row.tag != f"{{{NAMESPACE}}}TrackMeta":
            raise ValueError("GD3 returned an invalid track listing")
        if is_nil(row):
            continue
        number = integer(row, "TrackNumber", minimum=1)
        if number in rows or number > 99:
            raise ValueError("GD3 returned duplicate or invalid track numbers")
        rows[number] = row
    expected = {
        track.number for track in layout.tracks if track.kind == TrackKind.AUDIO
    }
    known = {track.number for track in layout.tracks}
    if not expected <= rows.keys() or not rows.keys() <= known:
        raise ValueError("GD3 album does not match the disc's track numbers")
    tracks = tuple(
        _track(track, rows[track.number]) if track.number in rows else track
        for track in match.candidate.record.tracks
    )

    compilation = text(album, "Compilation").casefold()
    if compilation not in ("", "true", "false"):
        raise ValueError("GD3 returned an invalid compilation flag")
    various_artists = None if not compilation else compilation == "true"
    tags = _tags(
        album,
        (
            ("Genre", "GENRE"),
            ("SubGenre1", "STYLE"),
            ("SubGenre2", "INSTRUMENT"),
            ("SubGenre3", "GENRE"),
            ("ArtistSort", "ALBUMARTISTSORT"),
            ("CatalogNumber", "CATALOGNUMBER"),
            ("Country", "RELEASECOUNTRY"),
            ("Language", "LANGUAGE"),
            ("Period", "PERIOD"),
        ),
    )
    record = replace(
        match.candidate.record,
        metadata=AlbumMetadata(
            title=text(album, "Album"),
            artist=text(album, "Artist"),
            genre=tag_text(tags, "GENRE"),
            year=text(album, "AlbumYear"),
            publisher=text(album, "Publisher"),
            conductor=text(album, "Conductor"),
            various_artists=various_artists,
        ),
        tracks=tracks,
        tags=tags,
        artwork=_artwork(album),
    )
    return replace(
        match.candidate,
        record=record,
        requires_details=False,
        details=ReleaseDetails(
            date=text(album, "AlbumYear"),
            country=text(album, "Country"),
            labels=(
                ReleaseLabel(
                    name=text(album, "Publisher"),
                    catalogue_number=text(album, "CatalogNumber"),
                ),
            ),
            format="CD",
        ),
    )
