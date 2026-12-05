"""CDPLAYER.INI: Windows CD Player's disc key and EAC's entries."""

from pathlib import Path

import pytest

from openaudiocopy.application.cdplayer_ini import (
    cdplayer_ini_location,
    record_entry,
    record_key,
    write_cdplayer_ini,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.disc_metadata.cdplayer_ini import (
    CdPlayerEntry,
    IniEncoding,
    cdplayer_key,
    decode_ini,
    read_entry,
    write_entries,
)
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.library.model import (
    AlbumMetadata,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)


def test_the_key_sums_each_track_s_packed_start() -> None:
    # Starts 00:02:00, 05:00:00 and 10:00:30 with the 150-sector lead-in.
    starts = [0, 5 * 60 * 75 - 150, 10 * 60 * 75 + 30 - 150]
    expected = (0 << 16 | 2 << 8) + (5 << 16) + (10 << 16 | 30)

    assert cdplayer_key(starts, 20 * 60 * 75) == f"{expected:X}"


def test_one_or_two_tracks_also_add_the_first_frame_and_the_disc_length() -> None:
    starts = [32]  # 00:02:32
    lead_out = 40_000
    expected = (2 << 8 | 32) + 32 + (lead_out - 32)

    assert cdplayer_key(starts, lead_out) == f"{expected:X}"


def test_the_key_has_no_leading_zeros_and_bad_tables_are_refused() -> None:
    # 00:02:00 + 00:15:25 + 00:28:50, packed and summed.
    assert cdplayer_key([0, 1000, 2000], 3000) == "2D4B"
    with pytest.raises(ValueError, match="1 and 99"):
        cdplayer_key([], 100)
    with pytest.raises(ValueError, match="order"):
        cdplayer_key([500], 400)


ENTRY = CdPlayerEntry("Artist", "Album", ("One", "Two"))


def test_a_new_section_is_added_with_eac_s_keys() -> None:
    text = write_entries("[OTHER]\nartist=Someone\n", [("1A2B", ENTRY)])

    assert text == (
        "[OTHER]\nartist=Someone\n\n[1A2B]\nartist=Artist\ntitle=Album\n"
        "numtracks=2\n0=One\n1=Two\n"
    )
    assert read_entry(text, "1a2b") == ENTRY
    assert read_entry(text, "OTHER") == CdPlayerEntry("Someone", "", ())


def test_an_existing_section_is_updated_key_by_key() -> None:
    old = (
        '[1A2B]\nEntryType=1\nARTIST=Old\ntitle="Old album"\nnumtracks=3\n'
        "0=a\n1=b\n2=c\norder=0 1 2\n\n[NEXT]\ntitle=Kept\n"
    )

    text = write_entries(old, [("1A2B", ENTRY)])

    # Keys EAC does not write, and stale track keys, stay as Windows leaves them.
    assert text == (
        "[1A2B]\nEntryType=1\nartist=Artist\ntitle=Album\nnumtracks=2\n"
        "0=One\n1=Two\n2=c\norder=0 1 2\n\n[NEXT]\ntitle=Kept\n"
    )
    assert read_entry(old, "1A2B") == CdPlayerEntry("Old", "Old album", ("a", "b", "c"))


def test_line_breaks_do_not_start_stray_keys() -> None:
    text = write_entries("", [("1", CdPlayerEntry("A\nB", "T", ("x\r\ny=z",)))])

    assert read_entry(text, "1") == CdPlayerEntry("A B", "T", ("x y=z",))


def test_files_keep_their_encoding_and_new_files_are_unicode(tmp_path: Path) -> None:
    path = tmp_path / "cdplayer.ini"
    unicode_entry = CdPlayerEntry("Björk", "Ποίημα", ("Joga",))

    assert write_cdplayer_ini(path, [("1", unicode_entry)], CancellationToken()) == 1
    assert path.read_bytes().startswith(b"\xff\xfe")
    assert decode_ini(path.read_bytes())[1] == IniEncoding.UTF16

    ansi = tmp_path / "ansi.ini"
    ansi.write_bytes("[X]\r\ntitle=Café\r\n".encode("cp1252"))
    write_cdplayer_ini(ansi, [("1", ENTRY)], CancellationToken())
    text, encoding = decode_ini(ansi.read_bytes())
    assert encoding == IniEncoding.ANSI
    assert text.startswith("[X]\r\ntitle=Café\r\n")
    # A title ANSI cannot hold turns the file into UTF-16 rather than losing it.
    write_cdplayer_ini(ansi, [("2", unicode_entry)], CancellationToken())
    text, encoding = decode_ini(ansi.read_bytes())
    assert encoding == IniEncoding.UTF16
    assert read_entry(text, "2") == unicode_entry
    assert read_entry(text, "X") == CdPlayerEntry("", "Café", ())


def test_windows_keeps_the_file_in_its_own_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WINDIR", r"C:\Windows")

    windows = cdplayer_ini_location(tmp_path, platform="win32")
    assert windows.name == "cdplayer.ini" and str(windows).startswith("C:")
    assert cdplayer_ini_location(tmp_path, platform="linux") == (
        tmp_path / "cdplayer.ini"
    )


def record(*identifiers: DiscIdentifier) -> DiscRecord:
    return DiscRecord(
        metadata=AlbumMetadata(title="Album", artist="Artist"),
        tracks=(
            TrackRecord(number=1, title="One", start=SectorAddress(0)),
            TrackRecord(number=2, title="Two", start=SectorAddress(1000)),
            TrackRecord(number=3, title=None, start=SectorAddress(2000)),
        ),
        lead_out=SectorAddress(3000),
        identifiers=identifiers,
    )


def test_saved_discs_use_eac_s_stored_key_or_their_own_tracks() -> None:
    assert record_key(record()) == "2D4B"
    stored = DiscIdentifier("cdplayer_ini", "000abc12")
    assert record_key(record(stored)) == "ABC12"
    assert record_entry(record()) == CdPlayerEntry(
        "Artist", "Album", ("One", "Two", "")
    )
    # A data track after the audio keeps its own empty title.
    assert record_entry(record(), [1, 2, 3, 4]).tracks == ("One", "Two", "", "")
