"""EAC's database export lines: one templated text line per track of a disc.

EAC 1.8 calls these "database export lines" (Database Options → Export) and
writes them with Database → Export CD Information To → DB Text File and Export
Whole Database To → DB Text File.
"""

from collections.abc import Mapping

from openaudiocopy.core.models.checksums import (
    ChecksumAlgorithm,
    ChecksumPurpose,
    ResultPresence,
)

from .model import DiscRecord, TrackRecord

# EAC's startup default for DatabaseExportLine.
DEFAULT_EXPORT_LINE = "%tracknr%;%artist%;%title%;%tracklen%"

# EAC's edit limit on the Export page.
MAX_EXPORT_LINE_LENGTH = 250

# The reference list on EAC's Export page, in its order and wording.
EXPORT_LINE_TOKENS = (
    ("%title%", "Track title"),
    ("%artist%", "Track artist"),
    ("%tracknr%", "Track number"),
    ("%tracklen%", "Track length"),
    ("%composer%", "Track composer"),
    ("%albumtitle%", "CD title"),
    ("%albumartist%", "CD artist"),
    ("%albumcomposer%", "CD composer"),
    ("%albuminterpret%", "CD interpret"),
    ("%year%", "Release year"),
    ("%genre%", "ID3 music type"),
    ("%comment%", "CD Comment"),
    ("%numtracks%", "Total number of tracks on the CD"),
    ("%addtracknum%", "Track number (continued from last CD)"),
    ("%cddbtype%", "freedb music type"),
    ("%cddbid%", "freedb ID"),
    ("%cdnumber%", "Number of the CD within a set"),
    ("%totalcds%", "Number of CDs in a set"),
    ("%trackcrc%", "CRC value for the track"),
    ("%tab%", "Tabulator character"),
)

# EAC also accepts %% for a literal percent sign, though its list omits it.
LITERAL_PERCENT = "%%"

# Longest first, so that matching at a percent sign takes the whole token.
_TOKENS = sorted(
    (token for token, _description in EXPORT_LINE_TOKENS),
    key=len,
    reverse=True,
) + [LITERAL_PERCENT]

# EAC clamps a track length to 100 minutes before formatting it.
_MAX_LENGTH_SECTORS = 450_000


def _parse(template: str) -> list[str]:
    """Split a template into literal text and lower-case tokens, as EAC reads it.

    EAC compares tokens without regard to case. A percent sign that starts no
    known token makes the line invalid.
    """
    parts: list[str] = []
    literal = ""
    position = 0

    while position < len(template):
        if template[position] != "%":
            literal += template[position]
            position += 1
            continue

        token = next(
            (
                candidate
                for candidate in _TOKENS
                if template[position : position + len(candidate)].casefold()
                == candidate
            ),
            None,
        )
        if token is None:
            end = template.find("%", position + 1)
            unknown = template[position : end + 1] if end >= 0 else template[position:]
            raise ValueError(f"Unknown field in the database export line: {unknown}")

        if literal:
            parts.append(literal)
            literal = ""
        parts.append(token)
        position += len(token)

    if literal:
        parts.append(literal)

    return parts


def validate_export_line(template: str) -> None:
    """Reject a line EAC's Export page would reject: it needs a field and no unknown."""
    if len(template) > MAX_EXPORT_LINE_LENGTH:
        raise ValueError(
            "The database export line is limited to "
            f"{MAX_EXPORT_LINE_LENGTH} characters"
        )

    parts = _parse(template)

    if not any(part.startswith("%") for part in parts):
        raise ValueError("The database export line needs a field such as %title%")


def track_length(sectors: int) -> str:
    """EAC's h:mm:ss.cc track length, in hundredths of a second rounded down."""
    sectors = max(0, min(_MAX_LENGTH_SECTORS, sectors))
    seconds, frames = divmod(sectors, 75)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{frames * 100 // 75:02d}"


def recorded_copy_crcs(record: DiscRecord) -> dict[int, str]:
    """Each track's saved copy CRC, when the library holds exactly one value."""
    values: dict[int, set[str]] = {}

    for checksum in record.checksums:
        if (
            checksum.purpose == ChecksumPurpose.COPY
            and checksum.definition.algorithm == ChecksumAlgorithm.CRC32
            and checksum.presence == ResultPresence.RECORDED
        ):
            values.setdefault(checksum.track_number, set()).add(checksum.value)

    # Different copies of a track disagree on its CRC; none of them is the
    # track's CRC.
    return {number: crcs.pop() for number, crcs in values.items() if len(crcs) == 1}


def _track_sectors(record: DiscRecord, index: int) -> int | None:
    track = record.tracks[index]
    if track.duration is not None:
        return track.duration

    if track.start is None:
        return None

    if index + 1 < len(record.tracks):
        following = record.tracks[index + 1].start
    else:
        following = record.lead_out

    if following is None:
        return None

    return following - track.start


def _cddb_identifier(record: DiscRecord) -> str:
    saved = next(
        (item.value for item in record.identifiers if item.scheme == "cddb"),
        "",
    )
    return saved.upper()


def _single_line(value: str | None) -> str:
    # One line per track: EAC writes values unchanged, but a line break inside
    # a comment would split a track's line.
    if not value:
        return ""

    return " ".join(value.splitlines())


def _track_values(
    record: DiscRecord,
    index: int,
    *,
    copy_crcs: Mapping[int, str],
    cddb_identifier: str,
) -> dict[str, str]:
    album = record.metadata
    track: TrackRecord = record.tracks[index]
    sectors = _track_sectors(record, index)

    first_number = record.tracks[0].number
    if album.track_number_start is None:
        continued_number = track.number
    else:
        continued_number = album.track_number_start + track.number - first_number

    return {
        "%title%": _single_line(track.title),
        "%artist%": _single_line(track.artist or album.artist),
        "%tracknr%": f"{track.number:02d}",
        "%tracklen%": track_length(sectors) if sectors is not None else "",
        "%composer%": _single_line(track.composer or album.composer),
        "%albumtitle%": _single_line(album.title),
        "%albumartist%": _single_line(album.artist),
        "%albumcomposer%": _single_line(album.composer),
        "%albuminterpret%": _single_line(album.performer),
        "%year%": _single_line(album.year),
        "%genre%": _single_line(album.genre),
        "%comment%": _single_line(album.comment),
        "%numtracks%": str(len(record.tracks)),
        "%addtracknum%": str(continued_number),
        "%cddbtype%": _single_line(album.category),
        "%cddbid%": cddb_identifier,
        "%cdnumber%": str(album.disc_number) if album.disc_number else "",
        "%totalcds%": str(album.disc_count) if album.disc_count else "",
        "%trackcrc%": copy_crcs.get(track.number, ""),
        "%tab%": "\t",
        LITERAL_PERCENT: "%",
    }


def export_lines(
    record: DiscRecord,
    template: str,
    *,
    copy_crcs: Mapping[int, str] | None = None,
    cddb_identifier: str | None = None,
) -> tuple[str, ...]:
    """One line per track, without line endings.

    Copy CRCs default to the record's saved ones. The freedb ID defaults to the
    record's saved CDDB identifier; a caller with the disc's full TOC passes the
    calculated one, which includes any data track.
    """
    validate_export_line(template)
    parts = _parse(template)

    if copy_crcs is None:
        copy_crcs = recorded_copy_crcs(record)

    if cddb_identifier is None:
        cddb_identifier = _cddb_identifier(record)

    lines = []

    for index in range(len(record.tracks)):
        values = _track_values(
            record,
            index,
            copy_crcs=copy_crcs,
            cddb_identifier=cddb_identifier,
        )
        lines.append("".join(values.get(part, part) for part in parts))

    return tuple(lines)
