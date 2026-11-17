from pathlib import Path

import pytest

from openaudiocopy.application.tagging.cue import rewrite_cue
from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.naming import NamingSettings


@pytest.mark.parametrize(
    ("stem", "codec"),
    (("Песен", "cp1251"), ("été", "cp1252"), ("Ã©", "cp1252")),
)
def test_rename_resolves_legacy_cue_using_referenced_files(
    tagged_file: Path, stem: str, codec: str
) -> None:
    source = tagged_file.rename(tagged_file.with_stem(stem))
    audio = source.read_bytes()
    cue = source.with_suffix(".cue")
    text = (
        f'REM COMMENT "{stem}"\r\nFILE "{source.name}" WAVE\r\n'
        "  TRACK 01 AUDIO\r\n    INDEX 01 00:00:00\r\n"
    )
    cue.write_bytes(text.encode(codec))
    token = CancellationToken()

    plan = prepare_changes(
        scan_files((source,), token),
        {},
        token,
        naming=NamingSettings(track="Renamed", folder="Album"),
        cue_paths=(cue,),
    )
    result = apply_changes(plan, token)

    assert result.status == "Completed", result.error
    target = plan.files[0].destination
    assert target.read_bytes() == audio
    assert not source.exists()
    assert cue.read_bytes() == text.replace(source.name, f"Album/{target.name}").encode(
        codec
    )


def test_ambiguous_encoding_stops_review_before_rename(tagged_file: Path) -> None:
    source = tagged_file.rename(tagged_file.with_stem("Ã©"))
    alternate = source.with_stem("é")
    alternate.write_bytes(source.read_bytes())
    cue = source.with_suffix(".cue")
    cue.write_bytes(f'FILE "{source.name}" WAVE\n'.encode("cp1252"))
    original = source.read_bytes(), alternate.read_bytes(), cue.read_bytes()
    token = CancellationToken()

    with pytest.raises(ValueError, match="Ambiguous CUE encoding"):
        prepare_changes(
            scan_files((source,), token),
            {},
            token,
            naming=NamingSettings(track="Renamed"),
            cue_paths=(cue,),
        )

    assert (source.read_bytes(), alternate.read_bytes(), cue.read_bytes()) == original
    assert not source.with_stem("Renamed").exists()


def test_missing_unselected_reference_stops_review(tagged_file: Path) -> None:
    cue = tagged_file.with_suffix(".cue")
    cue.write_text(f'FILE "{tagged_file.name}" WAVE\nFILE "missing.flac" WAVE\n')
    original = tagged_file.read_bytes(), cue.read_bytes()
    token = CancellationToken()

    with pytest.raises(ValueError, match='Cannot resolve CUE FILE "missing.flac"'):
        prepare_changes(
            scan_files((tagged_file,), token),
            {},
            token,
            naming=NamingSettings(track="Renamed"),
            cue_paths=(cue,),
        )

    assert (tagged_file.read_bytes(), cue.read_bytes()) == original
    assert not tagged_file.with_stem("Renamed").exists()


@pytest.mark.parametrize(
    ("codec", "bom"),
    (
        ("utf-8", b"\xef\xbb\xbf"),
        ("utf-16-le", b"\xff\xfe"),
        ("utf-16-be", b"\xfe\xff"),
    ),
)
def test_bom_resolves_encoding_and_is_preserved(
    tmp_path: Path, codec: str, bom: bytes
) -> None:
    source = tmp_path / "é.flac"
    source.touch()
    (tmp_path / "Ã©.flac").touch()
    cue = tmp_path / "album.cue"
    text = 'REM COMMENT "é"\r\nFILE "é.flac" WAVE\r\n'
    target = tmp_path / "Песен.flac"

    assert rewrite_cue(bom + text.encode(codec), cue, {source: target}) == (
        bom + text.replace(source.name, target.name).encode(codec)
    )


def test_ascii_rename_preserves_unknown_legacy_metadata(tmp_path: Path) -> None:
    source = tmp_path / "original.flac"
    source.touch()
    text = 'REM COMMENT "Описание"\nFILE "original.flac" WAVE\n'
    target = tmp_path / "renamed.flac"

    assert rewrite_cue(
        text.encode("cp1251"), tmp_path / "album.cue", {source: target}
    ) == text.replace(source.name, target.name).encode("cp1251")


def test_invalid_alternative_path_does_not_block_utf8_rename(tmp_path: Path) -> None:
    # Legacy decodings expand these bytes beyond the component-length limit on
    # Linux. That makes the alternative unusable, not the valid UTF-8 filename.
    source = tmp_path / ("é" * 100 + ".flac")
    source.touch()
    text = f'FILE "{source.name}" WAVE\n'
    target = tmp_path / "renamed.flac"

    assert rewrite_cue(text.encode(), tmp_path / "album.cue", {source: target}) == (
        f'FILE "{target.name}" WAVE\n'.encode()
    )


def test_unsupported_encoding_is_reported_before_rename(tmp_path: Path) -> None:
    source = tmp_path / "曲.flac"
    source.touch()
    data = f'FILE "{source.name}" WAVE\n'.encode("shift_jis")

    with pytest.raises(ValueError, match="Check the filenames and CUE text encoding"):
        rewrite_cue(data, tmp_path / "album.cue", {source: source.with_stem("New")})


def test_unicode_filename_requires_unambiguous_output_encoding(tmp_path: Path) -> None:
    source = tmp_path / "original.flac"
    source.touch()
    data = 'REM COMMENT "é"\nFILE "original.flac" WAVE\n'.encode()

    with pytest.raises(ValueError, match="Ambiguous CUE encoding"):
        rewrite_cue(data, tmp_path / "album.cue", {source: source.with_stem("été")})
