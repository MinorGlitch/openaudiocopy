"""Database export lines: every EAC token, its validation and the DB Text files."""

from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.library_files import (
    export_db_text,
    export_library_db_text,
    saved_copy_crcs,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.checksums import (
    ChecksumAlgorithm,
    ChecksumDefinition,
    ChecksumPurpose,
    ChecksumResult,
    ResultPresence,
    ZeroSamples,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.library.export_lines import (
    DEFAULT_EXPORT_LINE,
    EXPORT_LINE_TOKENS,
    export_lines,
    recorded_copy_crcs,
    track_length,
    validate_export_line,
)
from openaudiocopy.library.merge import MergeMode
from openaudiocopy.library.model import (
    AlbumMetadata,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)
from openaudiocopy.library.repository import Library

EVERY_TOKEN = "|".join(token for token, _description in EXPORT_LINE_TOKENS)


def copy_crc(track: int, value: str, purpose: ChecksumPurpose) -> ChecksumResult:
    return ChecksumResult(
        track_number=track,
        definition=ChecksumDefinition(ChecksumAlgorithm.CRC32, ZeroSamples.UNKNOWN),
        purpose=purpose,
        value=value,
        origin="eac",
    )


def album() -> DiscRecord:
    return DiscRecord(
        metadata=AlbumMetadata(
            title="Example Album",
            artist="Album Artist",
            composer="Album Composer",
            performer="Album Interpret",
            year="1999",
            genre="Jazz",
            comment="First line\r\nsecond line",
            category="jazz",
            disc_number=2,
            disc_count=3,
            track_number_start=11,
        ),
        tracks=(
            TrackRecord(
                number=1,
                title="Opening",
                artist="Guest Artist",
                composer="Track Composer",
                start=SectorAddress(0),
                duration=SectorCount(13_574),
            ),
            TrackRecord(number=2, title="Closing", start=SectorAddress(13_574)),
        ),
        lead_out=SectorAddress(27_074),
        identifiers=(DiscIdentifier("cddb", "0a0b0c02"),),
        checksums=(
            copy_crc(1, "1234abcd", ChecksumPurpose.COPY),
            copy_crc(1, "FFFFFFFF", ChecksumPurpose.TEST),
            copy_crc(2, "00000001", ChecksumPurpose.COPY),
            copy_crc(2, "00000002", ChecksumPurpose.COPY),
        ),
    )


def test_every_token_has_frozen_output() -> None:
    assert export_lines(album(), EVERY_TOKEN) == (
        "Opening|Guest Artist|01|0:03:00.98|Track Composer|Example Album|"
        "Album Artist|Album Composer|Album Interpret|1999|Jazz|"
        "First line second line|2|11|jazz|0A0B0C02|2|3|1234ABCD|\t",
        "Closing|Album Artist|02|0:03:00.00|Album Composer|Example Album|"
        "Album Artist|Album Composer|Album Interpret|1999|Jazz|"
        "First line second line|2|12|jazz|0A0B0C02|2|3||\t",
    )


def test_the_default_line_is_eacs() -> None:
    assert DEFAULT_EXPORT_LINE == "%tracknr%;%artist%;%title%;%tracklen%"
    assert export_lines(album(), DEFAULT_EXPORT_LINE) == (
        "01;Guest Artist;Opening;0:03:00.98",
        "02;Album Artist;Closing;0:03:00.00",
    )


def test_absent_values_are_empty_and_callers_may_supply_crcs_and_freedb_id() -> None:
    record = DiscRecord(tracks=(TrackRecord(number=4),))
    template = "%tracknr%;%addtracknum%;%tracklen%;%cddbid%;%trackcrc%;%year%"

    assert export_lines(record, template) == ("04;4;;;;",)
    assert export_lines(
        record,
        template,
        copy_crcs={4: "89ABCDEF"},
        cddb_identifier="01020304",
    ) == ("04;4;;01020304;89ABCDEF;",)


def test_tokens_ignore_case_and_double_percent_is_literal() -> None:
    # As in EAC, %% alone is a field for validation.
    validate_export_line("%%")
    assert export_lines(album(), "%TRACKNR% %Title% 100%%") == (
        "01 Opening 100%",
        "02 Closing 100%",
    )


@pytest.mark.parametrize(
    ("template", "message"),
    [
        ("%tracknr% %unknown%", "Unknown field in the database export line: %unknown%"),
        ("%title", "Unknown field in the database export line: %title"),
        ("50%", "Unknown field in the database export line: %"),
        ("", "needs a field"),
        ("plain text", "needs a field"),
        ("%title%" + "x" * 244, "limited to 250 characters"),
    ],
)
def test_invalid_lines_are_rejected(template: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_export_line(template)


@pytest.mark.parametrize(
    ("sectors", "text"),
    [
        (0, "0:00:00.00"),
        (1, "0:00:00.01"),
        (74, "0:00:00.98"),
        (75, "0:00:01.00"),
        (4_500, "0:01:00.00"),
        (270_000, "1:00:00.00"),
        (450_000, "1:40:00.00"),
        (450_001, "1:40:00.00"),
    ],
)
def test_track_length_uses_eacs_hundredths_and_clamp(sectors: int, text: str) -> None:
    assert track_length(sectors) == text


def test_a_tracks_copy_crc_needs_one_saved_copy_value() -> None:
    record = album()
    unknown = replace(
        copy_crc(1, "00000000", ChecksumPurpose.COPY),
        presence=ResultPresence.UNKNOWN,
    )

    assert recorded_copy_crcs(record) == {1: "1234ABCD"}
    assert recorded_copy_crcs(replace(record, checksums=(unknown,))) == {}


def save(library: Library, record: DiscRecord) -> None:
    library.commit(library.preview((record,)), {0: MergeMode.SEPARATE})


def test_db_text_files_are_utf16_with_bom_and_crlf(tmp_path: Path) -> None:
    destination = tmp_path / "CDInfo.txt"
    export_db_text(
        ((album(), None, None),),
        destination,
        "%tracknr%%tab%%title% ♪",
        CancellationToken(),
    )

    data = destination.read_bytes()
    assert data[:2] == b"\xff\xfe"
    assert data[2:].decode("utf-16-le") == "01\tOpening ♪\r\n02\tClosing ♪\r\n"


def test_the_whole_library_exports_by_artist_and_title(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite3")
    for artist, title in (("Zed", "Last"), ("Abba", "First"), ("Abba", "Second")):
        record = album()
        save(
            library,
            replace(
                record,
                metadata=replace(record.metadata, artist=artist, title=title),
                identifiers=(),
                checksums=(),
                tracks=record.tracks[:1],
                lead_out=SectorAddress(13_574),
            ),
        )
    destination = tmp_path / "CDInfo.txt"

    count = export_library_db_text(
        library, destination, "%albumartist% - %albumtitle%", CancellationToken()
    )

    assert count == 3
    assert destination.read_bytes().decode("utf-16") == (
        "Abba - First\r\nAbba - Second\r\nZed - Last\r\n"
    )
    with pytest.raises(ValueError, match="other than the current library"):
        export_library_db_text(
            library, library.path, DEFAULT_EXPORT_LINE, CancellationToken()
        )


def test_the_loaded_disc_uses_its_saved_copy_crcs(tmp_path: Path) -> None:
    path = tmp_path / "library.sqlite3"

    assert saved_copy_crcs(path, album()) == {}
    assert not path.exists()

    library = Library(path)
    save(library, album())
    unsaved = replace(
        album(),
        identifier="00000000-0000-4000-8000-000000000000",
        checksums=(),
    )

    assert saved_copy_crcs(path, unsaved) == {1: "1234ABCD"}
