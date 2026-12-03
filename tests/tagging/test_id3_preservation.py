from io import BytesIO
from pathlib import Path

import pytest
from mutagen.id3 import COMM, ID3, TIT2, TXXX
from support.tagging import ID3_INPUT, read_prefix_tags

from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from openaudiocopy.encoding.id3 import grouped_tags, read_metadata


@pytest.fixture
def mp3(tagged_file: Path) -> Path:
    return tagged_file


def apply_edit(path: Path, edit: TagEdit) -> None:
    cancel = CancellationToken()
    plan = prepare_changes(scan_files((path,), cancel), {path: edit}, cancel)
    result = apply_changes(plan, cancel)
    assert result.status == "Completed", result.error


@ID3_INPUT
def test_title_edit_preserves_access_to_id3v1_only_metadata(mp3: Path) -> None:
    info = read_prefix_tags(mp3)
    audio = mp3.read_bytes()[info.audio_start :]
    legacy = (
        b"TAG"
        + b"Original".ljust(30, b"\0")
        + b"Artist".ljust(30, b"\0")
        + b"Album".ljust(30, b"\0")
        + b"2001"
        + b"Comment".ljust(30, b"\0")
        + b"\x0d"
    )
    assert len(legacy) == 128
    mp3.write_bytes(audio + legacy)
    original = read_metadata(mp3)[0]
    edit = TagEdit((FieldEdit("TITLE", ("New title",)),))

    apply_edit(mp3, edit)

    assert grouped_tags(read_metadata(mp3)[0].values) == grouped_tags(
        edit.apply(original).values
    )
    assert mp3.read_bytes()[read_prefix_tags(mp3).audio_start :] == audio + legacy


@ID3_INPUT
def test_unnamed_custom_frame_survives_an_unrelated_edit(mp3: Path) -> None:
    document = ID3(mp3)
    document.add(TXXX(encoding=3, desc="", text=["Private value"]))
    document.save(mp3, v2_version=4)

    apply_edit(mp3, TagEdit((FieldEdit("TITLE", ("New title",)),)))

    assert ID3(mp3)["TXXX:"].text == ["Private value"]
    assert ID3(mp3)["TIT2"].text == ["New title"]


@ID3_INPUT
def test_comment_replacement_preserves_original_language_and_value_groups(
    mp3: Path,
) -> None:
    document = ID3()
    document.add(TIT2(encoding=3, text=["Title"]))
    document.add(COMM(encoding=3, lang="fra", desc="Notes", text=["a", "b"]))
    document.add(COMM(encoding=3, lang="deu", desc="Notes", text=["c"]))
    document.save(mp3, v2_version=4)
    original = ID3(mp3)
    values = tuple(
        value + " edited"
        for name, value in read_prefix_tags(mp3).tags.values
        if name == "COMMENT"
    )

    apply_edit(mp3, TagEdit((FieldEdit("COMMENT", values),)))

    actual = ID3(mp3)
    for key, frame in original.items():
        if key.startswith("COMM:"):
            assert actual[key].text == [value + " edited" for value in frame.text]
            assert actual[key].lang == frame.lang
            assert actual[key].desc == frame.desc


@ID3_INPUT
@pytest.mark.parametrize("version", (3, 4))
@pytest.mark.parametrize("padding", (0, 4096))
def test_chapters_follow_audio_when_tag_size_changes(
    mp3: Path, version: int, padding: int
) -> None:
    from mutagen.id3 import CHAP, CTOC

    document = ID3(mp3)
    document.add(
        CHAP(
            element_id="chapter",
            start_time=0,
            end_time=100,
            start_offset=0,
            end_offset=0,
            sub_frames=[TIT2(encoding=3, text=["Chapter title"])],
        )
    )
    document.add(
        CHAP(
            element_id="timed",
            start_time=100,
            end_time=200,
            start_offset=0xFFFFFFFF,
            end_offset=0xFFFFFFFF,
        )
    )
    document.add(
        CTOC(element_id="contents", flags=3, child_element_ids=["chapter", "timed"])
    )
    document.save(mp3, v2_version=version, padding=lambda _: padding)
    old_start = read_prefix_tags(mp3).audio_start
    chapter = document["CHAP:chapter"]
    chapter.start_offset = old_start
    chapter.end_offset = old_start + 200
    document.save(mp3, v2_version=version, padding=lambda _: padding)
    original = read_prefix_tags(mp3)
    assert original.audio_start == old_start
    audio = mp3.read_bytes()[old_start:]
    old_frames = ID3(mp3, translate=False)

    apply_edit(mp3, TagEdit((FieldEdit("TITLE", ("A much larger title " * 30,)),)))

    actual = read_prefix_tags(mp3)
    assert actual.audio_start != old_start
    assert (actual.audio_start > old_start) == (padding == 0)
    frames = ID3(mp3, translate=False)
    assert frames["CHAP:chapter"].start_offset == actual.audio_start
    assert frames["CHAP:chapter"].end_offset == actual.audio_start + 200
    assert frames["CHAP:chapter"].start_time == 0
    assert frames["CHAP:chapter"].end_time == 100
    assert frames["CHAP:chapter"].sub_frames == old_frames["CHAP:chapter"].sub_frames
    assert frames["CHAP:timed"] == old_frames["CHAP:timed"]
    assert frames["CTOC:contents"] == old_frames["CTOC:contents"]
    assert frames.version[1] == version
    assert mp3.read_bytes()[actual.audio_start :] == audio


def test_nested_chapter_positions_are_relocated_without_changing_other_bytes() -> None:
    from mutagen.id3 import CHAP, CTOC

    from openaudiocopy.audiofiles.tagging.id3_positions import relocate_audio_positions
    from openaudiocopy.core.models.id3 import Id3Version
    from openaudiocopy.core.tagging.id3 import parse_tag, tag_header

    child = CHAP(
        element_id="nested",
        start_time=1,
        end_time=2,
        start_offset=300,
        end_offset=0xFFFFFFFF,
    )
    document = ID3()
    document.add(
        CTOC(
            element_id="root", flags=3, child_element_ids=["nested"], sub_frames=[child]
        )
    )
    stream = BytesIO()
    document.save(stream, v2_version=4, v1=0, padding=lambda _: 0)
    (raw,) = parse_tag(stream.getvalue()).frames
    relocated = relocate_audio_positions(raw, 4, 300, 800)
    assert len(relocated) == len(raw)
    restored = ID3(
        BytesIO(tag_header(Id3Version.V2_4, len(relocated)) + relocated),
        translate=False,
    )
    chapter = restored["CTOC:root"].sub_frames["CHAP:nested"]
    assert chapter.start_offset == 800
    assert chapter.end_offset == 0xFFFFFFFF
    assert (chapter.start_time, chapter.end_time) == (1, 2)


def test_encoded_chapter_is_refused_when_audio_would_move() -> None:
    from openaudiocopy.audiofiles.tagging.id3_positions import relocate_audio_positions

    raw = b"CHAP" + b"\0\0\0\x10" + b"\0\x08" + b"\0" * 16
    with pytest.raises(ValueError, match="Cannot move audio"):
        relocate_audio_positions(raw, 4, 300, 800)
    assert relocate_audio_positions(raw, 4, 300, 300) == raw


@ID3_INPUT
@pytest.mark.parametrize("padding", (0, 4096))
@pytest.mark.parametrize("bits", (8, 16))
def test_seek_index_follows_audio_when_tag_size_changes(
    mp3: Path, padding: int, bits: int
) -> None:
    from mutagen.id3 import ASPI, TLEN

    document = ID3(mp3)
    fractions = [0, 1 << (bits - 2), 1 << (bits - 1), (1 << bits) - 1]
    audio_length = len(mp3.read_bytes()) - read_prefix_tags(mp3).audio_start
    document.add(TLEN(encoding=3, text=["1000"]))
    document.add(ASPI(S=0, L=audio_length - 11, N=4, b=bits, Fi=fractions))
    document.save(mp3, v2_version=4, padding=lambda _: padding)
    old_start = read_prefix_tags(mp3).audio_start
    document["ASPI"].S = old_start + 11
    document.save(mp3, v2_version=4, padding=lambda _: padding)
    assert read_prefix_tags(mp3).audio_start == old_start
    audio = mp3.read_bytes()[old_start:]

    apply_edit(mp3, TagEdit((FieldEdit("TITLE", ("A much larger title " * 30,)),)))

    actual = read_prefix_tags(mp3)
    assert (actual.audio_start > old_start) == (padding == 0)
    frame = ID3(mp3)["ASPI"]
    index_start = frame.S
    assert index_start == actual.audio_start + 11
    assert (frame.L, frame.N, frame.b, frame.Fi) == (
        audio_length - 11,
        4,
        bits,
        fractions,
    )
    assert mp3.read_bytes()[actual.audio_start :] == audio


@pytest.mark.parametrize(
    "start,bits,point_count,point_bytes,flags",
    (
        (100, 8, 2, b"\0\x80", 0),  # Start points into the original tag.
        (0xFFFFFFFF, 8, 2, b"\0\x80", 0),  # Relocation would overflow.
        (300, 12, 2, b"\0\x80", 0),  # Unsupported index width.
        (300, 8, 3, b"\0\x80", 0),  # Truncated point list.
        (300, 8, 1, b"\0\x80", 0),  # Unaccounted point bytes.
        (300, 8, 2, b"\0\x80", 8),  # Compressed frame body.
    ),
)
def test_seek_index_refuses_unusable_positions_before_rewriting(
    start: int, bits: int, point_count: int, point_bytes: bytes, flags: int
) -> None:
    from openaudiocopy.audiofiles.tagging.id3_positions import relocate_audio_positions
    from openaudiocopy.core.tagging.id3 import syncsafe

    body = (
        start.to_bytes(4, "big")
        + (1000).to_bytes(4, "big")
        + point_count.to_bytes(2, "big")
        + bytes((bits,))
        + point_bytes
    )
    raw = b"ASPI" + syncsafe(len(body)) + bytes((0, flags)) + body
    with pytest.raises(ValueError, match="ID3"):
        relocate_audio_positions(raw, 4, 300, 800)
    assert relocate_audio_positions(raw, 4, 300, 300) == raw


def test_seek_index_changes_only_its_absolute_start_bytes() -> None:
    from openaudiocopy.audiofiles.tagging.id3_positions import relocate_audio_positions

    # Independent raw ID3v2.4 frame: S=311, L=1000, N=2, b=8, Fi=[0, 128].
    raw = b"ASPI\0\0\0\x0d\x20\0\0\0\x01\x37\0\0\x03\xe8\0\x02\x08\0\x80"
    expected = raw[:10] + (811).to_bytes(4, "big") + raw[14:]
    assert relocate_audio_positions(raw, 4, 300, 800) == expected
    assert relocate_audio_positions(expected, 4, 800, 300) == raw
