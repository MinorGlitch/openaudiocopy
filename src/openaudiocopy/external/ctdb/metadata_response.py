"""Decode CTDB's metadata XML without changing the disc's measured layout.

The shipped CTDBResponseMeta types and current lookup2.php agree on this contract.
Metadata has no verified track timing: candidates remain proposals for user review.
"""

import re
import xml.etree.ElementTree as ET
from contextlib import suppress
from uuid import UUID

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.core.verification.ctdb.records import NAMESPACE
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

from .metadata_artwork import cover_url

MAX_METADATA_BYTES = 8 * 1024 * 1024
MAX_CANDIDATES = 200
SOURCE_NAMES = {
    "musicbrainz": "MusicBrainz",
    "discogs": "Discogs",
    "freedb": "freedb",
    "ctdb": "CUETools DB",
}


def _text(value: str | None, maximum: int = 4096) -> str:
    if value is None:
        return ""
    if len(value) > maximum or "\0" in value:
        raise ValueError("CTDB metadata text exceeds its limit")
    return value


def _children(node: ET.Element, name: str, limit: int) -> list[ET.Element]:
    result = node.findall(f"{{{NAMESPACE}}}{name}")
    if len(result) > limit:
        raise ValueError(f"CTDB metadata has too many {name} fields")
    return result


def _extra(node: ET.Element) -> str:
    fields = _children(node, "extra", 1)
    if not fields:
        return ""
    if len(fields[0]):
        raise ValueError("Invalid CTDB extended text")
    return _text(fields[0].text, 65536)


def _number(value: str | None) -> int | None:
    if not value:
        return None
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= 65535:
        raise ValueError("Invalid CTDB disc number")
    return int(value)


def _covers(node: ET.Element) -> tuple[CoverChoice, ...]:
    result = []
    seen = set()
    for image in _children(node, "coverart", 100):
        raw_url = _text(image.get("uri")) or _text(image.get("uri150"))
        try:
            url = cover_url(raw_url)
        except ValueError:
            # A stale external image address does not make album text unusable.
            continue
        if url in seen:
            continue
        seen.add(url)
        primary = image.get("primary", "false") in ("true", "1")
        result.append(
            CoverChoice(
                release_id="",
                identifier=url,
                label="Front cover" if primary else f"Artwork {len(result) + 1}",
                role="front" if primary else "other",
                provider="ctdb",
            )
        )
    return tuple(result)


def _track_rows(
    node: ET.Element,
    layout: DiscLayout,
) -> tuple[tuple[ET.Element, DiscTrack], ...]:
    rows = _children(node, "track", 99)
    audio = tuple(track for track in layout.tracks if track.kind == TrackKind.AUDIO)
    if len(rows) == len(audio):
        return tuple(zip(rows, audio, strict=True))
    if len(rows) == len(layout.tracks):
        return tuple(
            (row, track)
            for row, track in zip(rows, layout.tracks, strict=True)
            if track.kind == TrackKind.AUDIO
        )
    raise ValueError("CUETools DB result has an incomplete track mapping")


def _identity(node: ET.Element) -> tuple[str, str]:
    source = _text(node.get("source"), 32)
    identifier = _text(node.get("id"), 200)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", source) or not identifier:
        raise ValueError("CUETools DB result lacks a valid source or identifier")
    return source, identifier


def _candidate(node: ET.Element, layout: DiscLayout) -> MetadataCandidate:
    source, identifier = _identity(node)
    artist = _text(node.get("artist"))
    genre = _text(node.get("genre"))
    disc_number = _number(node.get("discnumber"))
    disc_count = _number(node.get("disccount"))
    labels = tuple(
        ReleaseLabel(
            name=_text(row.get("name")), catalogue_number=_text(row.get("catno"))
        )
        for row in _children(node, "label", 100)
    )
    releases = _children(node, "release", 100)
    dates = tuple(dict.fromkeys(_text(row.get("date")) for row in releases))
    countries = tuple(dict.fromkeys(_text(row.get("country")) for row in releases))
    year = _text(node.get("year"))
    disc_name = _text(node.get("discname"))
    tags = tuple(
        (name, value)
        for name, value in (
            ("GENRE", genre),
            ("DISCSUBTITLE", disc_name),
            *(("LABEL", label.name) for label in labels),
            *(("CATALOGNUMBER", label.catalogue_number) for label in labels),
            *(("RELEASECOUNTRY", country) for country in countries),
        )
        if value
    )
    identifiers = [DiscIdentifier("ctdb-metadata", f"{source}:{identifier}")]
    release_id = ""
    if source == "musicbrainz":
        with suppress(ValueError):
            release_id = str(UUID(identifier))
        if release_id:
            identifiers.append(DiscIdentifier("musicbrainz-release", release_id))
            tags += (("MUSICBRAINZ_ALBUMID", release_id),)
    elif source == "discogs" and re.fullmatch(r"[0-9]{1,20}", identifier):
        identifiers.append(DiscIdentifier("discogs-release", identifier))
        tags += (("DISCOGS_RELEASE_ID", identifier),)

    tracks = tuple(
        TrackRecord(
            number=track.number,
            title=_text(row.get("name")),
            artist=_text(row.get("artist")) or artist,
            extended=_extra(row),
            start=track.start,
            duration=SectorCount(
                min(track.end, layout.session_for(track).lead_out) - track.start
            ),
        )
        for row, track in _track_rows(node, layout)
    )
    if not tracks:
        raise ValueError("Metadata lookup requires audio tracks")
    last = next(track for track in layout.tracks if track.number == tracks[-1].number)
    record = DiscRecord(
        metadata=AlbumMetadata(
            title=_text(node.get("album")),
            artist=artist,
            year=year,
            genre=genre,
            upc=_text(node.get("barcode")),
            extended=_extra(node),
            disc_number=disc_number,
            disc_count=disc_count,
        ),
        tracks=tracks,
        lead_out=layout.session_for(last).lead_out,
        identifiers=tuple(identifiers),
        tags=tags,
    )
    return MetadataCandidate(
        record=record,
        source="CUETools DB · " + SOURCE_NAMES.get(source, source),
        description=disc_name,
        release_id=release_id,
        medium=disc_number or 1,
        details=ReleaseDetails(
            date="; ".join(value for value in dates if value) or year,
            country="; ".join(value for value in countries if value),
            labels=labels,
        ),
        covers=_covers(node),
    )


def parse_candidates(data: bytes, layout: DiscLayout) -> tuple[MetadataCandidate, ...]:
    if not data or len(data) > MAX_METADATA_BYTES:
        raise ValueError("CTDB metadata response has an invalid size")
    try:
        text = data.decode("utf-8-sig")
        if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
            raise ValueError("CTDB metadata cannot declare entities")
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as error:
        raise ValueError("Invalid CTDB metadata XML") from error
    if root.tag != f"{{{NAMESPACE}}}ctdb":
        raise ValueError("Unexpected CTDB metadata response root")
    if root.get("status", "") not in ("", "ok", "success"):
        raise ValueError("CUETools DB returned a service error")
    if sum(1 for _ in root.iter()) > 32768:
        raise ValueError("CTDB metadata response has too many elements")
    if any(
        child.tag not in (f"{{{NAMESPACE}}}entry", f"{{{NAMESPACE}}}metadata")
        for child in root
    ):
        raise ValueError("Unexpected content in CTDB metadata response")

    result = []
    for node in _children(root, "metadata", MAX_CANDIDATES):
        # The live service emits <metadata/> for an absent result and <entry/>
        # for a metadata-only query. Neither is a usable metadata candidate.
        if not node.attrib and not len(node) and not (node.text or "").strip():
            continue
        result.append(_candidate(node, layout))
    return tuple(result)
