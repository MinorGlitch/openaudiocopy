"""ID3 tags in every major version, as Compression Options → ID3 Tag sets them."""

from io import BytesIO
from pathlib import Path

import pytest
from mutagen.id3 import ID3
from openaudiocopy_mp3 import encoder
from pytestqt.qtbot import QtBot
from support.encoding import PNG, pcm_input

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.encoding.command_templates import template_for
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import (
    AudioPicture,
    AudioTags,
    CommandSettings,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.core.models.id3 import (
    CommentMode,
    CommentSettings,
    Id3Settings,
    Id3Text,
    Id3v1,
    Id3Version,
    comment_text,
)
from openaudiocopy.core.tagging.id3 import (
    BinaryFrame,
    CommentFrame,
    PictureFrame,
    TextFrame,
    UserTextFrame,
    id3v1_tag,
    id3v2_tag,
    unsynchronise,
)
from openaudiocopy.encoding.command import CommandAdapter
from openaudiocopy.encoding.id3 import read_metadata
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.encoding.mp3 import Mp3Adapter
from openaudiocopy.importing.eac.profile_reader import WireField
from openaudiocopy.importing.eac.profiles import map_fields
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.id3 import check_cover_name, id3_settings
from openaudiocopy.ui.main_window import MainWindow

FRAMES = (
    TextFrame("TIT2", ("Dancing Queen",)),
    TextFrame("TPE1", ("ABBA", "Ánni ő")),
    TextFrame("TDRC", ("2006-05-01",)),
    TextFrame("TRCK", ("3/18",)),
    UserTextFrame("BARCODE", ("123",)),
    CommentFrame("CRC : 1234ABCD"),
    PictureFrame(PNG, "image/png", 3, "Front"),
    BinaryFrame("MCDI", b"\x00\x12\x01\x01"),
    TextFrame("TLEN", ("231000",)),
)


@pytest.mark.parametrize("unsync", [False, True])
@pytest.mark.parametrize("text", list(Id3Text))
@pytest.mark.parametrize("version", list(Id3Version))
def test_every_version_is_read_back_by_mutagen(
    version: Id3Version, text: Id3Text, unsync: bool
) -> None:
    tag = id3v2_tag(
        FRAMES,
        version,
        text=text,
        padding=100,
        unsynchronisation=unsync,
        separate_values=False,
    )
    assert tag[3] == {"2.2": 2, "2.3": 3, "2.4": 4}[version]
    assert bool(tag[5] & 0x80) == unsync
    document = ID3(BytesIO(tag))
    artists = [str(value) for value in document["TPE1"].text]
    # Asked to join them, only ID3v2.4 still keeps repeated values apart.
    assert artists == (
        ["ABBA", "Ánni ő"] if version == Id3Version.V2_4 else ["ABBA/Ánni ő"]
    )
    assert str(document["TDRC"].text[0]) == "2006-05-01"
    assert str(document["TRCK"]) == "3/18"
    assert document["MCDI"].data == b"\x00\x12\x01\x01"
    assert document.getall("APIC")[0].data == PNG


@pytest.mark.parametrize("version", [Id3Version.V2_2, Id3Version.V2_3])
def test_older_versions_keep_repeated_values_apart_by_default(
    version: Id3Version,
) -> None:
    document = ID3(BytesIO(id3v2_tag(FRAMES[:2], version)))
    assert [str(value) for value in document["TPE1"].text] == ["ABBA", "Ánni ő"]


def test_text_is_latin_1_when_it_fits_and_utf_16_when_it_does_not() -> None:
    tag = id3v2_tag(
        (TextFrame("TIT2", ("Café",)), TextFrame("TPE1", ("Ánni ő",))),
        Id3Version.V2_3,
        text=Id3Text.LATIN1_OR_UTF16,
    )
    document = ID3(BytesIO(tag))
    assert document["TIT2"].encoding == 0 and str(document["TIT2"]) == "Café"
    assert document["TPE1"].encoding == 1 and str(document["TPE1"]) == "Ánni ő"
    # UTF-8 needs ID3v2.4; elsewhere such a field is UTF-16.
    utf8 = ID3(BytesIO(id3v2_tag(FRAMES[:2], Id3Version.V2_4, text=Id3Text.UTF8)))
    assert utf8["TPE1"].encoding == 3
    older = ID3(BytesIO(id3v2_tag(FRAMES[:2], Id3Version.V2_3, text=Id3Text.UTF8)))
    assert older["TPE1"].encoding == 1


def test_id3v2_2_names_its_picture_by_format_and_refuses_others() -> None:
    tag = id3v2_tag((PictureFrame(PNG, "image/png"),), Id3Version.V2_2)
    assert b"PICPNG" not in tag and b"PIC" in tag and b"PNG" in tag
    with pytest.raises(ValueError, match="cannot hold a image/webp"):
        id3v2_tag((PictureFrame(b"RIFF", "image/webp"),), Id3Version.V2_2)


def test_unsynchronisation_breaks_every_false_sync() -> None:
    assert unsynchronise(b"\xff\xe0\xff\x00\xff\x10\xff") == (
        b"\xff\x00\xe0\xff\x00\x00\xff\x10\xff\x00"
    )


def test_id3v1_tags_as_eac_writes_them() -> None:
    v10 = id3v1_tag(Id3v1.V1_0, title="T" * 40, artist="Ánni", year="2006-05")
    assert len(v10) == 128 and v10[:3] == b"TAG"
    assert v10[3:33] == b"T" * 28 + b".."
    assert v10[33:37] == "Ánni".encode("latin-1")
    assert v10[93:97] == b"2006" and v10[127] == 255
    v11 = id3v1_tag(Id3v1.V1_1, comment="hello", track=3, genre=13)
    assert v11[97:125] == b"hello".ljust(28, b"\0")
    assert v11[125:127] == b"\x00\x03" and v11[127] == 13
    assert id3v1_tag(Id3v1.NONE, title="x") == b""


def test_comment_choices_read_as_in_eac() -> None:
    values = dict(cd_comment="CD", track_number=3, disc_id=0x0206C501, crc="abcd1234")
    assert comment_text(CommentSettings(), **values) == "CD"
    assert comment_text(CommentSettings(CommentMode.TRACK), **values) == "Track 3"
    assert comment_text(CommentSettings(CommentMode.CRC), **values) == "CRC : ABCD1234"
    assert (
        comment_text(CommentSettings(CommentMode.DISC_ID), **values)
        == "freedbID : 0206C501"
    )
    text = CommentSettings(CommentMode.TEXT, "Ripped with care")
    assert comment_text(text, **values) == "Ripped with care"


TAGS = AudioTags(
    (
        ("TITLE", "Dancing Queen"),
        ("ARTIST", "ABBA"),
        ("ALBUM", "Number Ones"),
        ("ALBUMARTIST", "ABBA"),
        ("DATE", "2006"),
        ("GENRE", "Pop"),
        ("TRACKNUMBER", "3"),
        ("TRACKTOTAL", "18"),
        ("DISCNUMBER", "1"),
        ("DISCTOTAL", "2"),
        ("COMMENT", "Ωmega"),
    ),
    (AudioPicture(PNG, 3, "Front"),),
)


@pytest.mark.parametrize(
    "settings",
    [
        Id3Settings(),
        Id3Settings(version=Id3Version.V2_2, v1=Id3v1.V1_1, padding_kb=2),
        Id3Settings(
            version=Id3Version.V2_4,
            text=Id3Text.LATIN1_OR_UTF16,
            unsynchronisation=True,
            track_total=False,
        ),
        Id3Settings(version=None, v1=Id3v1.V1_0),
    ],
    ids=["default", "v2.2+v1.1", "v2.4-unsync", "v1-only"],
)
def test_mp3_files_are_tagged_and_checked_as_set(
    tmp_path: Path, settings: Id3Settings
) -> None:
    source = pcm_input(tmp_path)
    preset = OutputPreset(identifier="mp3", settings=Mp3Settings())
    metadata = prepare_metadata(TAGS, preset, settings)
    from dataclasses import replace

    metadata = replace(
        metadata, disc_toc=b"\x00\x0a\x01\x01", encoder_credit="OpenAudioCopy (test)"
    )
    token, adapter = CancellationToken(), Mp3Adapter()
    output = tmp_path / "out.mp3"
    adapter.encode(
        source.path,
        output,
        source.digest,
        metadata,
        preset,
        adapter.resolve(preset, token),
        token,
        lambda *_: None,
    )
    data = output.read_bytes()
    if settings.version is None:
        assert not data.startswith(b"ID3")
    else:
        assert data[:3] == b"ID3" and data[3] == int(settings.version[-1])
        document = ID3(output)
        assert str(document["TRCK"]) == ("3/18" if settings.track_total else "3")
        assert str(document["TPOS"]) == "1/2"
        assert str(document["TENC"]) == "OpenAudioCopy (test)"
        assert document["MCDI"].data == b"\x00\x0a\x01\x01"
        assert int(str(document["TLEN"])) > 0
        actual, warnings = read_metadata(output)
        assert not warnings and ("TRACKTOTAL", "18") in actual.values
    if settings.v1 != Id3v1.NONE:
        assert data[-128:-125] == b"TAG"
        assert (data[-3:-1] == b"\x00\x03") == (settings.v1 == Id3v1.V1_1)


def test_preferences_and_eac_profiles_set_the_id3_page() -> None:
    preferences = Preferences()
    assert id3_settings(preferences) == Id3Settings()
    preferences.update(
        {
            "id3/v1": True,
            "id3/v1_1": True,
            "id3/version": "2.4",
            "id3/text": "utf-8",
            "id3/padding_kb": 4,
        }
    )
    assert id3_settings(preferences) == Id3Settings(
        version=Id3Version.V2_4, v1=Id3v1.V1_1, padding_kb=4, text=Id3Text.UTF8
    )

    preferences.update({"id3/cover_to_folder": True, "id3/cover_name": "a/b"})
    with pytest.raises(ValueError, match="Invalid Filename"):
        check_cover_name(preferences.snapshot)

    def number(name: str, value: int, size: int = 1) -> WireField:
        return WireField(name, value.to_bytes(size, "little"))

    result = map_fields(
        (
            number("UseID3V2", 1),
            number("ID3V2Padding", 2, 4),
            number("WriteV1Tags", 1),
            number("UseID3V11", 1),
            number("WriteID3UTF16", 0),
            number("WriteCoverToFolder", 1),
            WireField("CoverFolder", "cover\0".encode("utf-16-le"), True),
        )
    )
    values = result.settings.values
    assert values["id3/padding_kb"] == 2 and values["id3/v1_1"] is True
    assert values["id3/text"] == "latin-1 or utf-16"
    assert values["id3/cover_name"] == "cover"


def test_a_command_line_mp3_can_get_an_id3_tag(tmp_path: Path) -> None:
    source = pcm_input(tmp_path)
    template = template_for("lame")
    preset = OutputPreset(
        identifier="command-lame",
        name="My LAME",
        executable=str(encoder()),
        write_tags=True,
        embed_cover=False,
        settings=CommandSettings(
            scheme="lame",
            extension="mp3",
            arguments=f"{template.options} %source% %dest%",
        ),
    )
    metadata = prepare_metadata(TAGS, preset)
    token, adapter = CancellationToken(), CommandAdapter()
    output = tmp_path / "work" / "out.mp3"
    output.parent.mkdir()
    adapter.encode(
        source.path,
        output,
        source.digest,
        metadata,
        preset,
        adapter.resolve(preset, token),
        token,
        lambda *_: None,
    )
    document = ID3(output)
    assert document.version[:2] == (2, 3)
    assert str(document["TIT2"]) == "Dancing Queen"


def test_extraction_writes_the_crc_comment_and_the_cover_file(
    qtbot: QtBot, tmp_path: Path
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "drive/offset/accuraterip": False,
            "comment/mode": "crc",
            "id3/cover_to_folder": True,
            "id3/cover_name": "folder",
        },
        outputs=(OutputPreset(identifier="mp3", settings=Mp3Settings()),),
    )
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    controller = window.controller
    controller.load_virtual("quick")
    insertion = controller.insertion
    insertion.dismiss()
    qtbot.waitUntil(lambda: not insertion.runner.busy)
    window.model.check_all(False)
    window.model.check_rows([0], True)

    rip = tmp_path / "rip"
    rip.mkdir()
    dialog = controller.start_extraction(rip, compressed=True)
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=60000)
    result = dialog.job_result
    assert result is not None
    assert result.phase == JobPhase.COMPLETED, result.failure
    mp3 = next(item for item in result.outputs if item.path.suffix == ".mp3")
    copy_crc = result.tracks[0].digest
    assert copy_crc is not None
    actual, _ = read_metadata(mp3.path)
    assert ("COMMENT", f"CRC : {copy_crc.crc32.upper()}") in actual.values
    covers = list(mp3.path.parent.glob("folder.*"))
    assert len(covers) == 1 and covers[0].stat().st_size > 0
