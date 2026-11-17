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
    assert any("Encoder scheme" in note.message for note in result.notes)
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
    builtin = map_fields((WireField("ExternalEncoderType", (7).to_bytes(4, "little")),))
    assert builtin.outputs is None
    assert any("no verified native mapping" in note.message for note in builtin.notes)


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
