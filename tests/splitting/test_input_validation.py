"""WAV chunk boundaries and resolved metadata must survive file-job preparation."""

import struct
from dataclasses import replace
from pathlib import Path

import pytest
from support.audio import read_audio, write_audio
from support.splitting import PCM

from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import MetadataPreference, SplitOptions
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.tags import overlay_tags
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.encoding.metadata import read_metadata


def riff_chunk(name: bytes, data: bytes) -> bytes:
    return name + struct.pack("<I", len(data)) + data + bytes(len(data) % 2)


def write_wave(path: Path, data: bytes, *, other_chunks: bool = False) -> None:
    body = b"WAVE" + riff_chunk(
        b"fmt ", struct.pack("<HHIIHH", 1, 2, 44100, 176400, 4, 16)
    )
    if other_chunks:
        body += riff_chunk(b"JUNK", b"odd")
    body += riff_chunk(b"data", data)
    if other_chunks:
        body += riff_chunk(b"LIST", b"INFO" + riff_chunk(b"ICMT", b"comment\0"))
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


@pytest.mark.parametrize("tail_bytes", [1, 2, 3])
def test_incomplete_stereo_frame_is_rejected_before_split_output(
    tmp_path: Path, tail_bytes: int
) -> None:
    source = tmp_path / "source.wav"
    write_wave(source, PCM + bytes(tail_bytes), other_chunks=True)
    cue = tmp_path / "source.cue"
    cue.write_text('FILE "source.wav" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n')
    destination = tmp_path / "outputs"
    destination.mkdir()

    with pytest.raises(ValueError, match="incomplete stereo frame"):
        prepare_split(
            cue,
            destination,
            SplitOptions(SplitMode.WITH_GAPS),
            CancellationToken(),
        )
    assert not tuple(destination.iterdir())


def test_riff_padding_and_metadata_are_not_mistaken_for_audio(tmp_path: Path) -> None:
    path = tmp_path / "source.wav"
    expected = PCM + b"\x01\x00\x02\x00"  # Complete frame, incomplete CD sector.
    write_wave(path, expected, other_chunks=True)
    source = FileSource.inspect(path)
    assert source.frames == len(expected) // 4

    actual = bytearray()
    source.stream(
        (SampleRange(SampleFramePosition(0), SampleFramePosition(source.frames)),),
        CancellationToken(),
        actual.extend,
    )
    assert actual == expected


@pytest.mark.parametrize("missing_bytes", [1, 2, 3, 4])
@pytest.mark.parametrize("extend_riff", [False, True])
def test_declared_but_missing_audio_bytes_fail_before_split(
    tmp_path: Path, missing_bytes: int, extend_riff: bool
) -> None:
    source = tmp_path / "source.wav"
    write_wave(source, PCM)
    data = bytearray(source.read_bytes())
    struct.pack_into("<I", data, data.index(b"data") + 4, len(PCM) + missing_bytes)
    if extend_riff:
        struct.pack_into("<I", data, 4, len(data) - 8 + missing_bytes)
    source.write_bytes(data)

    cue = tmp_path / "source.cue"
    cue.write_text('FILE "source.wav" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n')
    destination = tmp_path / "outputs"
    destination.mkdir()
    with pytest.raises(ValueError, match="truncated"):
        prepare_split(
            cue,
            destination,
            SplitOptions(SplitMode.WITH_GAPS),
            CancellationToken(),
        )
    assert not tuple(destination.iterdir())


@pytest.mark.parametrize("missing_bytes", [1, 2, 3])
def test_declared_complete_frame_must_be_physically_present(
    tmp_path: Path, missing_bytes: int
) -> None:
    source = tmp_path / "source.wav"
    write_wave(source, PCM)
    data = bytearray(source.read_bytes())
    # Keep RIFF's outer extent honest, but overstate the data by one full frame.
    data.extend(bytes(4 - missing_bytes))
    struct.pack_into("<I", data, 4, len(data) - 8)
    struct.pack_into("<I", data, data.index(b"data") + 4, len(PCM) + 4)
    source.write_bytes(data)
    with pytest.raises(ValueError, match="truncated"):
        FileSource.inspect(source)


@pytest.mark.parametrize(
    "barcode,isrc,structured",
    [
        ("0123456789012", "GBABC2600001", True),
        ("012345678901", "GB-ABC-26-00001", False),
        ("not a catalog", "not an ISRC", False),
    ],
)
def test_inherited_identifiers_produce_reimportable_cue(
    tmp_path: Path, barcode: str, isrc: str, structured: bool
) -> None:
    tags = (("BARCODE", barcode), ("ISRC", isrc), ("COMMENT", "Retained comment"))
    write_audio(tmp_path / "source.flac", PCM, tags)
    cue = tmp_path / "source.cue"
    cue.write_text('FILE "source.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n')
    token = CancellationToken()
    options = SplitOptions(SplitMode.WITH_GAPS)
    plan = prepare_split(cue, tmp_path, options, token)
    result = run_split(plan, token)

    assert result.status == "Completed", result.error
    assert read_audio(result.outputs[0].path) == PCM
    output = result.cue_sheets[0]
    text = output.read_text()
    assert (f"CATALOG {barcode}\n" in text) == structured
    assert (f"    ISRC {isrc}\n" in text) == structured
    imported = parse_cue(output.read_bytes())
    combined = overlay_tags(imported.tags, imported.tracks[0].tags)
    assert all(pair in combined for pair in tags)
    assert all(pair in plan.encoding.metadata[0].tags.values for pair in tags)
    # Exercise actual file resolution and planning, not just text parsing.
    again = prepare_split(output, tmp_path, options, token)
    assert again.layout.output.files[0].frames == len(PCM) // 4


def test_oversized_inherited_comment_fails_preflight_without_losing_native_tag(
    tmp_path: Path,
) -> None:
    comment = "Original comment " * 600
    write_audio(tmp_path / "source.flac", PCM, (("COMMENT", comment),))
    cue = tmp_path / "source.cue"
    cue.write_text('FILE "source.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n')
    destination = tmp_path / "outputs"
    destination.mkdir()
    options = SplitOptions(SplitMode.WITH_GAPS, encodings=(OutputPreset(),))
    token = CancellationToken()
    with pytest.raises(ValueError, match="CUE line .* exceeds 8192 characters"):
        prepare_split(cue, destination, options, token)
    assert not tuple(destination.iterdir())

    plan = prepare_split(cue, destination, replace(options, create_cue=False), token)
    assert ("COMMENT", comment) in plan.encoding.metadata[0].tags.values
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert ("COMMENT", comment) in read_metadata(result.outputs[0].path).tags


@pytest.mark.parametrize("separate_files", [False, True])
def test_inherited_metadata_is_preserved_in_wave_split_cue(
    tmp_path: Path, separate_files: bool
) -> None:
    shared = (
        ("ALBUM", "Saved album"),
        ("DATE", "2026"),
        ("GENRE", "Rock"),
        ("GENRE", "Alternative"),
        ("COMMENT", "Original comment"),
    )
    text = 'FILE "first.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
    if separate_files:
        write_audio(tmp_path / "first.flac", PCM[: 6 * 2352], shared)
        write_audio(tmp_path / "second.flac", PCM[6 * 2352 :], shared)
        text += 'FILE "second.flac" WAVE\nTRACK 02 AUDIO\nINDEX 01 00:00:00\n'
    else:
        write_audio(tmp_path / "first.flac", PCM, shared)
        text += "TRACK 02 AUDIO\nINDEX 01 00:00:06\n"
    cue = tmp_path / "source.cue"
    cue.write_text(text)
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, SplitOptions(SplitMode.CORRECTED), token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert b"".join(read_audio(output.path) for output in result.outputs) == PCM

    exported = parse_cue(result.cue_sheets[0].read_bytes())
    assert exported.album.title == "Saved album"
    for file, track in zip(plan.layout.output.files, exported.tracks, strict=True):
        tags = overlay_tags(exported.tags, track.tags)
        for key in {key for key, _ in shared}:
            assert tuple(pair for pair in tags if pair[0] == key) == tuple(
                pair for pair in shared if pair[0] == key
            )
        planned = plan.encoding.tags_for(file).values
        assert all(pair in planned for pair in shared)


def test_cue_overrides_and_file_specific_tags_keep_their_scope(tmp_path: Path) -> None:
    for name, tags in (
        (
            "first",
            (
                ("GENRE", "First genre"),
                ("COMMENT", "First comment"),
                ("ISRC", "GBABC2600001"),
            ),
        ),
        (
            "second",
            (("GENRE", "Second genre"), ("COMMENT", "Second comment")),
        ),
    ):
        write_audio(tmp_path / f"{name}.flac", PCM[: 6 * 2352], tags)
    cue = tmp_path / "source.cue"
    cue.write_text(
        'REM GENRE "CUE genre"\nREM GENRE "Another CUE genre"\n'
        'FILE "first.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
        'FILE "second.flac" WAVE\nTRACK 02 AUDIO\n'
        'REM COMMENT "CUE track comment"\nINDEX 01 00:00:00\n'
    )
    token = CancellationToken()
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(SplitMode.WITH_GAPS, metadata_preference=MetadataPreference.CUE),
        token,
    )
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    exported = parse_cue(result.cue_sheets[0].read_bytes())
    first, second = (
        overlay_tags(exported.tags, track.tags) for track in exported.tracks
    )
    for tags in (first, second):
        assert tuple(pair for pair in tags if pair[0] == "GENRE") == (
            ("GENRE", "CUE genre"),
            ("GENRE", "Another CUE genre"),
        )
    assert ("COMMENT", "First comment") in first
    assert ("ISRC", "GBABC2600001") in first
    assert ("COMMENT", "CUE track comment") in second
    assert not any(key == "ISRC" for key, _ in second)
