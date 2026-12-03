"""Decode native output through the independent reading-side subchannel parsers."""

import sys
from dataclasses import replace
from pathlib import Path

import pytest
from support.writing import wave_file

from openaudiocopy.application.writing.prepare import prepare_disc
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.disc_metadata.cdtext import parse_cd_text
from openaudiocopy.core.layout.subchannel import decode_position
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.devices.writing.native import NativeWriter, plan_message
from openaudiocopy.devices.writing.protocol import run_helper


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


def _q(raw: bytes) -> bytes:
    """The Q subchannel of a rendered sector, from bit 6 of each P-W byte."""
    return bytes(
        sum(((raw[2352 + start + bit] >> 6) & 1) << (7 - bit) for bit in range(8))
        for start in range(0, 96, 8)
    )


def _sector(msf: bytes) -> int:
    minute, second, frame = (int(f"{value:02x}") for value in msf)
    return (minute * 60 + second) * 75 + frame - 150


def test_a_later_session_left_open_numbers_its_tracks_and_points_onward(
    tmp_path: Path,
) -> None:
    from openaudiocopy.core.writing.model import later_session

    path = tmp_path / "audio.wav"
    pcm = wave_file(path, 300 * 588)
    token = CancellationToken()
    opened = open_files((path, path), token)
    opened = replace(
        opened,
        project=replace(
            opened.project,
            tracks=(replace(opened.project.tracks[0], title="Later"),)
            + opened.project.tracks[1:],
        ),
    )
    session = later_session(lead_in=40000, number=2, first_track=5)
    options = WriteOptions(leave_open=True)
    with prepare_disc(
        opened, token, lambda _: None, directory=tmp_path, session=session
    ) as disc:
        plan = plan_message(disc, options)
        program = session.program
        lead_in = {
            "start": session.lead_in,
            "leave_open": True,
            "last_lead_out": 359849,
            "disc_lead_in": -11634,
            "writing_power": 0xD5,
        }

        def render_at(sectors: list[int]) -> list[bytes]:
            values = run_helper(
                {
                    "command": "render-sectors",
                    "plan": plan,
                    "sectors": sectors,
                    "lead_in": lead_in,
                },
                token,
                lambda _: None,
            )
            assert isinstance(values, list)
            return [bytes.fromhex(value) for value in values]

        # The program area: the session's first pregap, then tracks 5 and 6.
        pregap, first, second = render_at([program, program + 150, program + 450])
        for raw, track, index in ((pregap, 5, 0), (first, 5, 1), (second, 6, 1)):
            position = decode_position(raw[2352:])
            assert position is not None
            assert (position.track, position.index) == (track, index)
        assert first[:2352] == pcm[:2352]

        # The lead-in cycles through each point three sectors at a time:
        # tracks 5 and 6, A0, A1, A2, then B0 (later sessions have no C0).
        points = {}
        for raw in render_at([session.lead_in + 3 * n for n in range(6)]):
            q = _q(raw)
            points[q[2]] = q
        assert set(points) == {0x05, 0x06, 0xA0, 0xA1, 0xA2, 0xB0}
        assert points[0xA0][7] == 0x05 and points[0xA1][7] == 0x06
        assert _sector(points[0xA2][7:10]) == disc.plan.lead_out
        assert _sector(points[0x05][7:10]) == program + 150
        onward = points[0xB0]
        assert onward[0] & 15 == 5
        # The next session's program area: after this lead-out and a lead-in.
        assert _sector(onward[3:6]) == disc.plan.lead_out + 2250 + 4500
        assert onward[6] == 1
        assert _sector(onward[7:10]) == 359849

        packs = {}
        for raw in render_at(list(range(session.lead_in, session.lead_in + 8))):
            bits = 0
            for symbol in raw[2352:]:
                bits = (bits << 6) | (symbol & 63)
            text = bits.to_bytes(72, "big")
            for offset in range(0, 72, 18):
                packs[text[offset + 2]] = text[offset : offset + 18]
        payload = b"".join(packs[key] for key in sorted(packs))
        decoded = parse_cd_text(
            (len(payload) + 2).to_bytes(2, "big") + b"\0\0" + payload, (5, 6)
        )
        assert not decoded.issues
        fields = {
            (field.track, field.name): field.value for field in decoded.blocks[0].fields
        }
        assert fields[5, "TITLE"] == "Later"
