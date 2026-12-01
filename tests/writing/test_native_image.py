"""Decode native output through the independent reading-side subchannel parsers."""

import sys
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.writing.prepare import prepare_disc
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.disc_metadata.cdtext import parse_cd_text
from openaudiocopy.core.layout.subchannel import decode_position
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.devices.writing.native import NativeWriter, plan_message
from openaudiocopy.devices.writing.protocol import run_helper

from .test_preparation import wave_file


def render(plan: dict[str, object], sectors: list[int]) -> list[bytes]:
    values = run_helper(
        {"command": "render-sectors", "plan": plan, "sectors": sectors},
        CancellationToken(),
        lambda _: None,
    )
    assert isinstance(values, list)
    return [bytes.fromhex(value) for value in values]


def test_raw_image_audio_indices_codes_and_cdtext(tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    pcm = wave_file(path, 450 * 588)
    token = CancellationToken()
    opened = open_files((path, path), token)
    first = replace(
        opened.project.tracks[0],
        title="A long title that crosses several packs é",
        index_one=75 * 588,
        indices=(150 * 588,),
        isrc="USABC2400123",
        pre_emphasis=True,
        copy_permitted=True,
    )
    second = replace(opened.project.tracks[1], title="Second", pregap=75)
    opened = replace(
        opened,
        project=replace(
            opened.project,
            tracks=(first, second),
            title="Album",
            performer="Artist",
            catalog="1234567890123",
        ),
    )
    with prepare_disc(opened, token, lambda _: None, directory=tmp_path) as disc:
        NativeWriter().validate(disc, WriteOptions(), token)
        plan = plan_message(disc, WriteOptions())
        positions = [-150, 1, 75, 150, 450, 525, 975, 976]
        blocks = render(plan, positions)
        expected = [(1, 0), (1, 0), (1, 1), (1, 2), (2, 0), (2, 1), (170, 1), (170, 1)]
        for sector, raw, (track, index) in zip(
            positions, blocks, expected, strict=True
        ):
            position = decode_position(raw[2352:])
            assert position is not None
            assert (position.absolute, position.track, position.index) == (
                sector,
                track,
                index,
            )
        assert blocks[0][:2352] == bytes(2352)
        assert blocks[1][:2352] == pcm[:2352]
        assert blocks[4][:2352] == bytes(2352)
        assert blocks[5][:2352] == pcm[:2352]
        assert blocks[6][:2352] == bytes(2352)
        position = decode_position(blocks[2][2352:])
        assert position is not None and position.pre_emphasis

        catalog, isrc = render(plan, [90, 50])

        def q(raw: bytes) -> bytes:
            return bytes(
                sum(
                    ((raw[2352 + start + bit] >> 6) & 1) << (7 - bit)
                    for bit in range(8)
                )
                for start in range(0, 96, 8)
            )

        assert q(catalog)[0] & 15 == 2
        assert q(catalog)[1:8].hex() == "12345678901230"
        assert q(isrc)[0] & 15 == 3
        prefix = int.from_bytes(q(isrc)[1:5], "big") >> 2
        values = [(prefix >> (24 - 6 * n)) & 63 for n in range(5)]
        assert values == [37, 35, 17, 18, 19]
        assert q(isrc)[5:9].hex() == "24001230"

        packs = {}
        for raw in render(plan, list(range(-22650, -22642))):
            bits = 0
            for symbol in raw[2352:]:
                bits = (bits << 6) | (symbol & 63)
            text = bits.to_bytes(72, "big")
            for offset in range(0, 72, 18):
                pack = text[offset : offset + 18]
                packs[pack[2]] = pack
        payload = b"".join(packs[key] for key in sorted(packs))
        decoded = parse_cd_text(
            (len(payload) + 2).to_bytes(2, "big") + b"\0\0" + payload, (1, 2)
        )
        assert not decoded.issues
        # English, as EAC's cdrdao TOC declares it and libburn writes it.
        assert decoded.blocks[0].language == 0x09
        fields = {
            (field.track, field.name): field.value for field in decoded.blocks[0].fields
        }
        assert fields[1, "TITLE"] == first.title
        assert fields[2, "TITLE"] == "Second"
        assert fields[0, "TITLE"] == "Album"


@pytest.mark.skipif(sys.platform != "linux", reason="libburn renders these packs")
def test_libburn_cd_text_names_only_the_fields_the_disc_has(tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    opened = open_files((path, path), token)
    first = replace(opened.project.tracks[0], title="One", isrc="USABC2400123")
    second = replace(opened.project.tracks[1], title="Two")
    opened = replace(
        opened,
        project=replace(opened.project, tracks=(first, second), title="Album"),
    )

    def packs(options: WriteOptions) -> list[bytes]:
        with prepare_disc(opened, token, lambda _: None, directory=tmp_path) as disc:
            values = run_helper(
                {"command": "cd-text-packs", "plan": plan_message(disc, options)},
                token,
                lambda _: None,
            )
        assert isinstance(values, list)
        return [bytes.fromhex(value) for value in values]

    def pack_types(options: WriteOptions) -> set[int]:
        return {pack[0] for pack in packs(options)}

    # No performer or composer anywhere: those pack types must be absent, not
    # written as runs of empty strings. 0x8f is the block size information.
    assert pack_types(WriteOptions()) == {0x80, 0x8E, 0x8F}
    assert pack_types(WriteOptions(codes=False)) == {0x80, 0x8F}
    assert pack_types(WriteOptions(cd_text=False)) == set()

    # Block zero is English, as in the Windows raw image.
    payload = b"".join(packs(WriteOptions()))
    decoded = parse_cd_text(
        (len(payload) + 2).to_bytes(2, "big") + b"\0\0" + payload, (1, 2)
    )
    assert not decoded.issues
    assert decoded.blocks[0].language == 0x09


def test_unrepresentable_cdtext_fails_without_recorder_commands(tmp_path: Path) -> None:
    path = tmp_path / "source.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    opened = open_files((path,), token)
    opened = replace(opened, project=replace(opened.project, title="Песен"))
    with prepare_disc(opened, token, lambda _: None, directory=tmp_path) as disc:
        with pytest.raises(ValueError, match="CD-Text|Latin|represent"):
            NativeWriter().validate(disc, WriteOptions(), token)
        NativeWriter().validate(disc, WriteOptions(cd_text=False), token)


def test_unresolved_codes_are_excluded_only_by_explicit_choice(tmp_path: Path) -> None:
    path = tmp_path / "source.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    opened = open_files((path,), token)
    track = replace(opened.project.tracks[0], isrc="US-AB-C24-00123")
    opened = replace(
        opened,
        project=replace(opened.project, catalog="123", tracks=(track,)),
    )
    with prepare_disc(opened, token, lambda _: None, directory=tmp_path) as disc:
        with pytest.raises(ValueError, match="MCN"):
            NativeWriter().validate(disc, WriteOptions(), token)

        options = WriteOptions(codes=False)
        message = plan_message(disc, options)
        assert message["catalog"] == ""
        tracks = message["tracks"]
        assert isinstance(tracks, list) and tracks[0]["isrc"] == ""
        NativeWriter().validate(disc, options, token)


def test_native_helper_accepts_unicode_request_and_audio_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from functools import partial
    from tempfile import TemporaryDirectory

    from openaudiocopy.devices.writing import protocol

    directory = tmp_path / "Песен 音楽"
    directory.mkdir()
    monkeypatch.setattr(
        protocol, "TemporaryDirectory", partial(TemporaryDirectory, dir=directory)
    )
    source = directory / "audio.wav"
    wave_file(source, 300 * 588)
    token = CancellationToken()
    with prepare_disc(
        open_files((source,), token), token, lambda _: None, directory=directory
    ) as prepared:
        NativeWriter().validate(prepared, WriteOptions(), token)
