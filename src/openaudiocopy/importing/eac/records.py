"""EAC SQL rows become native metadata here; no SQLCE dependency is needed."""

from collections.abc import Mapping

from openaudiocopy.core.models.checksums import (
    ChecksumAlgorithm,
    ChecksumDefinition,
    ChecksumPurpose,
    ChecksumResult,
    ResultPresence,
    ZeroSamples,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.importing.model import ImportNote
from openaudiocopy.library.catalogs import CATEGORIES, GENRES
from openaudiocopy.library.model import (
    AlbumMetadata,
    Artwork,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)

Cell = str | int | bytes | None
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-.abcdefghijklmnopqrstuvwxyz"


def _text(row: Mapping[str, Cell], name: str) -> str | None:
    value = row.get(name)
    if value is None:
        return None

    if not isinstance(value, str) or "\0" in value or len(value) > 1_000_000:
        raise ValueError(f"Invalid text in {name}")

    # EAC escapes apostrophes in its SQL strings using this private-use character.
    # A literal original U+E001 cannot be distinguished from that escape.
    return value.replace("\ue001", "'")


def _integer(row: Mapping[str, Cell], name: str) -> int | None:
    value = row.get(name)
    if value is not None and (type(value) is not int or not -(2**31) <= value < 2**31):
        raise ValueError(f"Invalid integer in {name}")

    return value


def _packed_numbers(value: str, count: int) -> tuple[int, ...]:
    if len(value) != count * 6:
        raise ValueError("Packed integer count differs from the expected track count")

    result = []

    for start in range(0, len(value), 6):
        codes = [ALPHABET.find(char) for char in value[start : start + 6]]
        if min(codes) < 0 or codes[-1] > 3:
            raise ValueError("Malformed packed unsigned integer")

        absolute = sum(code << (6 * i) for i, code in enumerate(codes))
        result.append(absolute)

    return tuple(result)


def decode_positions(value: str | None, count: int) -> tuple[SectorAddress | None, ...]:
    if value is None or value == "":
        return (None,) * count

    # Stored offsets use CD absolute frames, whose origin precedes LBA 0 by 150.
    return tuple(
        SectorAddress(absolute - 150) for absolute in _packed_numbers(value, count)
    )


def _checksums(
    row: Mapping[str, Cell],
    count: int,
    notes: list[ImportNote],
) -> tuple[ChecksumResult, ...]:
    packed = _text(row, "crcs")
    if not packed:
        return ()

    values = _packed_numbers(packed, count * 2)
    results = tuple(
        ChecksumResult(
            track_number=index // 2 + 1,
            definition=ChecksumDefinition(ChecksumAlgorithm.CRC32, ZeroSamples.UNKNOWN),
            purpose=ChecksumPurpose.COPY if index % 2 == 0 else ChecksumPurpose.TEST,
            value=f"{value:08X}",
            origin="eac",
            presence=ResultPresence.RECORDED if value else ResultPresence.UNKNOWN,
        )
        for index, value in enumerate(values)
    )
    notes.append(
        ImportNote(
            "Checksums",
            "Copy and Test CRCs are historical. Their audio coverage and "
            "sample-selection settings are not stored.",
        )
    )

    if 0 in values:
        notes.append(
            ImportNote(
                "Checksums",
                "Zero values are retained with unknown presence: "
                "EAC also uses zero for an absent result.",
            )
        )

    return results


def _tracks(row: Mapping[str, Cell], name: str, count: int) -> tuple[str | None, ...]:
    value = _text(row, name)
    if value is None:
        return (None,) * count

    parts = value.split("\ue000")

    if parts[-1] == "" and len(parts) > count:
        parts.pop()  # A final field delimiter does not add a track.

    if len(parts) > count:
        raise ValueError(f"Too many track entries in {name}")

    return tuple(parts) + (None,) * (count - len(parts))


def _positive(
    row: Mapping[str, Cell], name: str, notes: list[ImportNote]
) -> int | None:
    value = _integer(row, name)
    if value is None or value == -1:
        return None

    if not 1 <= value <= 65535:
        notes.append(ImportNote(name, "Invalid numbering omitted."))
        return None

    return value


def _media_type(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"

    if data.startswith(b"BM"):
        return "image/bmp"

    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"

    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"

    return "application/octet-stream"


def _decode_tracks(
    row: Mapping[str, Cell],
    positions: tuple[SectorAddress | None, ...],
    lead_out: SectorAddress | None,
    artist: str | None,
) -> tuple[tuple[TrackRecord, ...], bool]:
    count = len(positions)
    legacy = _tracks(row, "track", count)
    titles = _tracks(row, "tracktitle", count)
    artists = _tracks(row, "trackartist", count)
    composers = _tracks(row, "trackcomposer", count)
    extended = _tracks(row, "exttrack", count)

    compilation = bool(artist and artist[:7].casefold() == "various") or (
        count > 1 and sum(" / " in (value or "") for value in legacy) >= count - 1
    )

    tracks = []
    for index in range(count):
        title, track_artist = titles[index], artists[index]
        old = legacy[index]

        if not title and old:
            if compilation and " / " in old:
                old_artist, title = (part.strip(" ") for part in old.split(" / ", 1))
                track_artist = track_artist or old_artist
            else:
                title = old
                track_artist = track_artist or artist

        start = positions[index]
        following = positions[index + 1] if index + 1 < count else lead_out
        duration = (
            SectorCount(following - start)
            if following is not None and start is not None
            else None
        )
        tracks.append(
            TrackRecord(
                number=index + 1,
                title=title,
                artist=track_artist,
                composer=composers[index],
                extended=extended[index],
                start=start,
                duration=duration,
            )
        )

    return tuple(tracks), compilation


def _album_metadata(
    row: Mapping[str, Cell],
    artist: str | None,
    compilation: bool,
    notes: list[ImportNote],
) -> AlbumMetadata:
    genre = _text(row, "mp3v2type")
    genre_index = _integer(row, "mp3type")

    if not genre and genre_index is not None and 0 <= genre_index < len(GENRES):
        genre = GENRES[genre_index]

    category_index = _integer(row, "musictype")
    category = (
        CATEGORIES[category_index]
        if category_index is not None and 0 <= category_index < len(CATEGORIES)
        else None
    )
    year = _integer(row, "year")
    disc_number = _positive(row, "cdnumber", notes)
    disc_count = _positive(row, "numtotalcds", notes)
    if disc_number is not None and disc_count is not None and disc_number > disc_count:
        raise ValueError("Disc number exceeds total discs")

    return AlbumMetadata(
        title=_text(row, "title"),
        artist=artist,
        composer=_text(row, "composer"),
        performer=_text(row, "albuminterpreter"),
        conductor=_text(row, "conductor"),
        ensemble=_text(row, "orchestra"),
        publisher=_text(row, "publisher"),
        year=str(year) if year is not None else None,
        genre=genre,
        category=category,
        comment=_text(row, "comment"),
        upc=_text(row, "cdcode"),
        extended=_text(row, "extdisc"),
        disc_number=disc_number,
        disc_count=disc_count,
        track_number_start=_positive(row, "firsttracknumber", notes),
        various_artists=True if compilation else None,
    )


def convert_row(row: Mapping[str, Cell]) -> tuple[DiscRecord, tuple[ImportNote, ...]]:
    notes: list[ImportNote] = []
    count = _integer(row, "numtracks")

    if count is None:
        count = 0

    if not 0 <= count <= 99:
        raise ValueError("Unsupported track count")

    positions = decode_positions(_text(row, "startpos"), count)
    end = _integer(row, "leadout")
    lead_out = SectorAddress(end - 150) if end is not None and end > 150 else None

    if end is not None and end not in (0, -1) and end <= 150:
        raise ValueError("Invalid lead-out")

    artist = _text(row, "artist")
    tracks, compilation = _decode_tracks(row, positions, lead_out, artist)
    metadata = _album_metadata(row, artist, compilation, notes)

    identifiers = []
    for name, scheme in (("cddbid", "cddb"), ("cdplayerini", "cdplayer_ini")):
        value = _integer(row, name)
        if value is not None:
            identifiers.append(DiscIdentifier(scheme, f"{value & 0xFFFFFFFF:08x}"))

    data = row.get("picture")
    if data is not None and not isinstance(data, bytes):
        raise ValueError("Invalid artwork data")

    artwork = (Artwork(data, _media_type(data)),) if data else ()
    checksums = _checksums(row, count, notes)

    for name in ("lyrics", "revision", "coverimageurl"):
        if row.get(name) not in (None, "", b"", 0, -1):
            notes.append(
                ImportNote(
                    name, "Legacy verification, service or unsupported content omitted."
                )
            )

    if any(isinstance(value, str) and "\ue001" in value for value in row.values()):
        notes.append(
            ImportNote(
                "Text",
                "EAC apostrophe escapes decoded; literal U+E001 is indistinguishable.",
            )
        )

    record = DiscRecord(
        metadata=metadata,
        tracks=tracks,
        lead_out=lead_out,
        identifiers=tuple(identifiers),
        artwork=artwork,
        checksums=checksums,
    )
    return record, tuple(notes)
