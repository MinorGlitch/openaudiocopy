"""Malformed CUE records cannot silently change the intended audio boundaries."""

import pytest

from openaudiocopy.core.cue.parser import MAX_CUE_BYTES, parse_cue

VALID = 'FILE "album image.wav" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'


@pytest.mark.parametrize(
    "text",
    [
        "",
        'FILE "x.wav" WAVE\n',
        VALID.replace("FILE", "FIL"),
        VALID.replace("FILE", "FILEX"),
        VALID.replace('image.wav"', "image.wav"),
        VALID.replace("AUDIO", "MODE1/2352"),
        VALID.replace("INDEX 01", "INDEX 02"),
        VALID.replace("00:00:00", "00:60:00"),
        VALID.replace("00:00:00", "00:00:75"),
        VALID.replace("00:00:00", "-1:00:00"),
        VALID.replace("TRACK 01", "TRACK 00"),
        VALID + "INDEX 01 00:00:01\n",
        VALID + "INDEX 02 00:00:10\nINDEX 03 00:00:09\n",
        VALID + "TRACK 01 AUDIO\nINDEX 01 00:00:10\n",
        VALID + 'TITLE "first"\nTITLE "second"\n',
        VALID.replace("INDEX", "PREGAP 00:00:01\nINDEX 00 00:00:00\nINDEX"),
        VALID + 'FILE "unused.wav" WAVE\n',
        VALID + "\0",
        VALID.replace("INDEX 01", "INDEX -1"),
        VALID.replace("INDEX 01", "INDEX 100"),
        VALID.replace("FILE", "INDEX 01 00:00:00\nFILE"),
    ],
)
def test_reject_malformed_or_ambiguous_structure(text: str) -> None:
    with pytest.raises(ValueError):
        parse_cue(text.encode())


def test_unicode_and_explicit_legacy_text_encodings() -> None:
    text = 'TITLE "Été"\n' + VALID
    assert parse_cue(text.encode("utf-16")).album.title == "Été"
    assert parse_cue(text.encode("utf-8-sig")).album.title == "Été"
    with pytest.raises(ValueError, match="encoding"):
        parse_cue(text.encode("cp1252"))
    assert parse_cue(text.encode("cp1252"), encoding="cp1252").album.title == "Été"


def test_cue_limits_and_windows_relative_filenames() -> None:
    with pytest.raises(ValueError, match="bytes"):
        parse_cue(bytes(MAX_CUE_BYTES + 1))
    with pytest.raises(ValueError, match="CUE line 1 exceeds 8192 characters"):
        parse_cue(("REM " + "x" * 8192).encode())
    document = parse_cue(
        VALID.replace("album image.wav", r"music\album image.wav").encode()
    )
    assert document.files == (r"music\album image.wav",)
