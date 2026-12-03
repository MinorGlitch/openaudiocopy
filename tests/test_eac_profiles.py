"""Verified source fixtures and native semantic conversion checks."""

from pathlib import Path

import pytest

from openaudiocopy.importing.eac.profile_reader import WireField, decode_fields
from openaudiocopy.importing.eac.profiles import map_fields, prepare_profile

FIXTURES = Path(__file__).parent / "fixtures/eac"


@pytest.mark.parametrize("version", ["1000", "1300"])
def test_complete_profile_matches_known_original_reader_values(version: str) -> None:
    result = prepare_profile(FIXTURES / f"fresh-EACV{version}-1-2-1.cfg")

    assert result.settings.get("extraction/recovery_quality") == "high"
    assert result.outputs is None
    assert any("no current encoder" in note.message for note in result.notes)
    assert result.settings.get("naming/scheme") == "%tracknr2% - %title%"
    assert not result.drives

    if version == "1000":
        assert "encoding/secondary/program" not in result.settings.values


@pytest.mark.parametrize("older", [False, True])
@pytest.mark.parametrize("suffix", ["cfe", "cfw", "cfc", "cfd"])
def test_public_typed_layouts_remain_partial(older: bool, suffix: str) -> None:
    result = prepare_profile(
        FIXTURES / f"fresh-typed{'1000' if older else ''}.{suffix}"
    )

    assert "metadata/online/proxy" not in result.settings.values

    if suffix == "cfd":
        assert not result.settings.values
        assert len(result.drives) == 2
        assert result.drives[0].settings.get("drive/offset/read_samples") == (
            53 if older else 37
        )
        assert result.drives[0].possible_names
    elif suffix == "cfw":
        assert "editor/general/undo_enabled" not in result.settings.values
        assert any(note.field == "EnableUndo" for note in result.notes)
        assert "normalization/enabled" not in result.settings.values
    elif older and suffix == "cfc":
        assert "encoding/secondary/program" not in result.settings.values


def test_normalization_uses_display_percent_and_last_template_wins() -> None:
    fields = (
        WireField("NormalizeToLevel", (0x7D70).to_bytes(4, "little")),
        WireField("FileNamingConvention", "First\0".encode("utf-16-le"), True),
        WireField("FileNamingConvention", "%title%\0".encode("utf-16-le"), True),
    )

    result = map_fields(fields)

    assert result.settings.get("normalization/target") == 98
    assert result.settings.get("naming/scheme") == "%title%"
    assert any("last value wins" in note.message for note in result.notes)


def test_malformed_setting_is_reported_without_fabricating_a_value() -> None:
    result = map_fields((WireField("NumberReads", (2).to_bytes(4, "little")),))

    assert "extraction/recovery_quality" not in result.settings.values
    assert result.notes[0].field == "NumberReads"


def test_custom_encoder_extension_is_the_effective_native_extension() -> None:
    result = map_fields(
        (
            WireField("ExternalEncoderType", (20).to_bytes(4, "little")),
            WireField("ExternalEncoderExtension", ".flac\0".encode("utf-16-le"), True),
        )
    )

    assert result.outputs is not None
    assert result.outputs[0].codec == "flac"
    # EAC's Ogg Vorbis scheme becomes OAC's oggenc template, with a note.
    builtin = map_fields((WireField("ExternalEncoderType", (7).to_bytes(4, "little")),))
    assert builtin.outputs is not None
    assert builtin.outputs[0].codec == "command"
    assert builtin.outputs[0].extension == ".ogg"
    assert any("template" in note.message for note in builtin.notes)
    # An encoder with no current program is still left out.
    obsolete = map_fields(
        (WireField("ExternalEncoderType", (14).to_bytes(4, "little")),)
    )
    assert obsolete.outputs is None
    assert any("no current encoder" in note.message for note in obsolete.notes)


@pytest.mark.parametrize("value", range(5))
def test_unused_comment_override_is_reported_instead_of_imported(value: int) -> None:
    result = map_fields(
        (WireField("ID3CommentFieldType", value.to_bytes(4, "little")),)
    )

    assert "tags/comment/mode" not in result.settings.values
    assert any(
        note.field == "ID3CommentFieldType" and "output preset" in note.message
        for note in result.notes
    )


@pytest.mark.parametrize(
    "name", ["fresh-typed.cfc", "fresh-typed1000.cfw", "fresh-EACV1300-1-2-1.cfg"]
)
def test_truncation_never_returns_partial_import(name: str) -> None:
    path = FIXTURES / name
    data = path.read_bytes()

    for length in (0, 15, 16, len(data) // 2, len(data) - 1):
        with pytest.raises(ValueError):
            decode_fields(data[:length], path.suffix)


def test_excessive_codec_count_and_unterminated_string() -> None:
    data = bytearray((FIXTURES / "fresh-EACV1300-1-2-1.cfg").read_bytes())
    data[544:548] = (257).to_bytes(4, "little")

    with pytest.raises(ValueError, match="codec count"):
        decode_fields(bytes(data), ".cfg")

    with pytest.raises(ValueError, match="Unterminated"):
        decode_fields("EACV1300".encode("utf-16-le") + b"x\0" * 32, ".cfc")


def test_trailing_extension_reported_and_discarded() -> None:
    path = FIXTURES / "fresh-typed.cfc"
    result = map_fields(decode_fields(path.read_bytes() + b"extension", path.suffix))

    assert any(note.field == "UnsupportedExtension" for note in result.notes)


def _number(name: str, value: int) -> WireField:
    return WireField(name, value.to_bytes(4, "little"))


def _text(name: str, value: str) -> WireField:
    return WireField(name, (value + "\0").encode("utf-16-le"), True)


def _flac_encoder(suffix: str) -> tuple[WireField, ...]:
    return (
        _number("ExternalEncoderType" + suffix, 20),
        _text("ExternalEncoderExtension" + suffix, ".flac"),
        _number("UseExternalEncoder" + suffix, 1),
    )


@pytest.mark.parametrize(("value", "mode"), [(1, "ask"), (0, "specified")])
def test_directory_use_one_asks_every_time(value: int, mode: str) -> None:
    result = map_fields((_number("DirectoryUse", value),))

    assert result.settings.get("directories/mode") == mode


@pytest.mark.parametrize(("value", "keep_wave"), [(1, False), (0, True)])
def test_deleting_wav_after_compression_is_not_keeping_it(
    value: int, keep_wave: bool
) -> None:
    result = map_fields((_number("ExternalEncoderDeleteSource", value),))

    assert result.settings.get("encoding/keep_wave") is keep_wave


def test_additional_filename_folders_become_the_additional_presets_folder() -> None:
    result = map_fields(
        (
            *_flac_encoder(""),
            *_flac_encoder("2nd"),
            _text("FileNamingConvention", "%albumartist%\\%albumtitle%\\%tracknr2%"),
            _text(
                "FileNamingConvention2nd",
                "Copies\\%albumartist%\\%albumtitle%\\%tracknr2% %title%",
            ),
            _number("FileNameReplaceSpaces", 0),
            _number("FileNameReplaceSpaces2nd", 1),
        )
    )

    assert result.outputs is not None
    primary, additional = result.outputs
    assert primary.folder is None
    assert additional.folder == "Copies/%albumartist%/%albumtitle%"
    notes = {note.field: note.message for note in result.notes}
    assert "named with the main naming scheme" in notes["FileNamingConvention2nd"]
    assert "omitted" in notes["FileNameReplaceSpaces2nd"]


def test_an_unchanged_additional_filename_writes_in_the_album_folder() -> None:
    scheme = "%albumartist%\\%albumtitle%\\%tracknr2% %title%"
    result = map_fields(
        (
            *_flac_encoder(""),
            *_flac_encoder("2nd"),
            _text("FileNamingConvention", scheme),
            _text("FileNamingConvention2nd", scheme),
            _number("FileNameReplaceSpaces", 1),
            _number("FileNameReplaceSpaces2nd", 1),
        )
    )

    assert result.outputs is not None
    assert [preset.folder for preset in result.outputs] == [None, None]
    assert not any(note.field.endswith("2nd") for note in result.notes)


def test_additional_filename_without_an_additional_encoder_is_omitted() -> None:
    result = map_fields(
        (*_flac_encoder(""), _text("FileNamingConvention2nd", "Copies\\%title%"))
    )

    assert result.outputs is not None
    assert [preset.folder for preset in result.outputs] == [None]
    assert any(
        note.field == "FileNamingConvention2nd" and "additional encoder" in note.message
        for note in result.notes
    )


def text_field(name: str, value: str) -> WireField:
    return WireField(name, (value + "\0").encode("utf-16-le"), True)


def test_proxy_settings_and_export_line_are_imported() -> None:
    result = map_fields(
        (
            WireField("UseProxy", b"\x01"),
            text_field("ProxyServer", "proxy.example"),
            WireField("ProxyPort", (3128).to_bytes(4, "little")),
            WireField("UseProxyAuthentification", b"\x01"),
            text_field("DatabaseExportLine", "%tracknr%%tab%%title%"),
        )
    )

    assert result.settings.values == {
        "network/proxy/enabled": True,
        "network/proxy/host": "proxy.example",
        "network/proxy/port": 3128,
        "network/proxy/authentication": True,
        "database/export_line": "%tracknr%%tab%%title%",
    }
    assert [note.field for note in result.notes] == ["UseProxyAuthentification"]


@pytest.mark.parametrize("version", ["1000", "1300"])
def test_a_fresh_profile_keeps_the_proxy_off_and_the_default_export_line(
    version: str,
) -> None:
    result = prepare_profile(FIXTURES / f"fresh-EACV{version}-1-2-1.cfg")
    fields = {
        "UseProxy",
        "ProxyServer",
        "ProxyPort",
        "UseProxyAuthentification",
        "DatabaseExportLine",
    }

    assert result.settings.get("network/proxy/enabled") is False
    assert "network/proxy/port" not in result.settings.values
    assert "database/export_line" not in result.settings.values
    assert not fields & {note.field for note in result.notes}


def test_an_unusable_proxy_or_export_line_is_reported_and_left_out() -> None:
    result = map_fields(
        (
            WireField("UseProxy", b"\x01"),
            text_field("ProxyServer", ""),
            WireField("ProxyPort", (70000).to_bytes(4, "little")),
            text_field("DatabaseExportLine", "%A;%T"),
        )
    )
    notes = {note.field: note.message for note in result.notes}

    assert result.settings.get("network/proxy/enabled") is False
    assert "network/proxy/port" not in result.settings.values
    assert "database/export_line" not in result.settings.values
    assert "outside the supported" in notes["ProxyPort"]
    assert "proxy is left off" in notes["UseProxy"]
    assert "Unknown field" in notes["DatabaseExportLine"]
