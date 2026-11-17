import hashlib
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.writing.prepare import prepare_disc
from openaudiocopy.application.writing.project import open_cue, open_files
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.writing.devices import (
    Recorder,
    WritableMedia,
    WriteCapabilities,
    WriteOptions,
    check_media,
)
from openaudiocopy.core.writing.model import (
    AudioSlice,
    DiscProject,
    DiscTrack,
    plan_disc,
)


def wave_file(path: Path, frames: int, value: int = 1223) -> bytes:
    pcm = struct.pack("<hh", value, -value) * frames
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    return pcm


def test_plan_records_gaps_indices_and_partial_sector() -> None:
    project = DiscProject(
        tracks=(
            DiscTrack(
                audio=(AudioSlice("a", 0, 450 * 588 + 17),),
                index_one=75 * 588,
                indices=(150 * 588,),
            ),
            DiscTrack(audio=(AudioSlice("b", 0, 300 * 588),), pregap=75),
        ),
    )
    plan = plan_disc(project)
    assert (plan.tracks[0].start, plan.tracks[0].index_one, plan.tracks[0].end) == (
        -150,
        75,
        451,
    )
    assert plan.tracks[0].indices == (150,)
    assert plan.tracks[0].padding_frames == 571
    assert (plan.tracks[1].start, plan.tracks[1].index_one, plan.lead_out) == (
        451,
        526,
        826,
    )


def test_prepared_audio_preserves_sources_and_adds_only_declared_padding(
    tmp_path: Path,
) -> None:
    source = tmp_path / "one.wav"
    pcm = wave_file(source, 300 * 588 + 1)
    original = source.read_bytes()
    token = CancellationToken()
    opened = open_files((source,), token)
    with prepare_disc(opened, token, lambda _: None, directory=tmp_path) as prepared:
        expected = bytes(150 * 2352) + pcm + bytes(587 * 4)
        assert prepared.pcm.read_bytes() == expected
        assert prepared.sha256 == hashlib.sha256(expected).hexdigest()
        target = prepared.pcm
    assert not target.exists()
    assert source.read_bytes() == original


def test_cue_preserves_recorded_and_silent_gaps(tmp_path: Path) -> None:
    source = tmp_path / "image.wav"
    pcm = wave_file(source, 825 * 588)
    cue = tmp_path / "image.cue"
    cue.write_text(
        'FILE "image.wav" WAVE\nTRACK 01 AUDIO\n'
        "INDEX 00 00:00:00\nINDEX 01 00:01:00\nINDEX 02 00:02:00\n"
        "TRACK 02 AUDIO\nPREGAP 00:01:00\nINDEX 01 00:07:00\n"
    )
    token = CancellationToken()
    opened = open_cue(cue, token)
    with prepare_disc(opened, token, lambda _: None, directory=tmp_path) as prepared:
        split = 525 * 2352
        assert (
            prepared.pcm.read_bytes()
            == bytes(150 * 2352) + pcm[:split] + bytes(75 * 2352) + pcm[split:]
        )
        assert prepared.plan.tracks[0].indices == (150,)
        assert prepared.plan.tracks[1].index_one == 600
        assert prepared.plan.lead_out == 900


def test_changed_source_fails_before_preparation(tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    wave_file(source, 300 * 588)
    token = CancellationToken()
    opened = open_files((source,), token)
    wave_file(source, 301 * 588)
    with (
        pytest.raises(ValueError, match="changed"),
        prepare_disc(opened, token, lambda _: None, directory=tmp_path),
    ):
        pytest.fail("Changed source was accepted")
    assert not tuple(tmp_path.glob("oac-write-*"))


def test_cancellation_cleans_working_audio(tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    wave_file(source, 300 * 588)
    token = CancellationToken()
    opened = open_files((source,), token)
    with (
        pytest.raises(JobCancelled),
        prepare_disc(opened, token, lambda _: token.cancel(), directory=tmp_path),
    ):
        pytest.fail("Cancelled preparation succeeded")
    assert not tuple(tmp_path.glob("oac-write-*"))


@pytest.mark.parametrize("offset", [-47, 47])
def test_write_correction_keeps_unshifted_reference(
    tmp_path: Path, offset: int
) -> None:
    source = tmp_path / "source.wav"
    pcm = wave_file(source, 300 * 588)
    token = CancellationToken()
    opened = open_files((source,), token)
    with prepare_disc(
        opened, token, lambda _: None, directory=tmp_path, write_offset=offset
    ) as prepared:
        expected = bytes(150 * 2352) + pcm
        assert prepared.pcm.read_bytes() == expected
        moved = prepared.written_pcm.read_bytes()
        shift = abs(offset) * 4
        assert len(moved) == len(expected)
        if offset > 0:
            assert moved == bytes(shift) + expected[:-shift]
        else:
            assert moved == expected[shift:] + bytes(shift)


def test_preflight_does_not_silently_downgrade_simulation() -> None:
    project = DiscProject((DiscTrack((AudioSlice("a", 0, 300 * 588),)),))
    media = WritableMedia(
        recorder=Recorder("recorder", "Recorder"),
        generation="insertion-1",
        kind="CD-R",
        blank=True,
        erasable=False,
        capacity=360000,
        speeds=(706,),
        capabilities=WriteCapabilities(True, True, True, True, False, False),
    )
    with pytest.raises(ValueError, match="simulate"):
        check_media(media, plan_disc(project), WriteOptions(simulate=True))
    prefix = (AudioSlice("prefix", 0, 150 * 588),)
    with pytest.raises(ValueError, match="before sector zero"):
        check_media(media, plan_disc(replace(project, prefix=prefix)), WriteOptions())


@pytest.mark.parametrize("pregap,additional", [(0, 0), (75, 0), (150, 0), (225, 75)])
def test_first_cue_pregap_includes_mandatory_prefix(
    tmp_path: Path, pregap: int, additional: int
) -> None:
    source = tmp_path / "image.wav"
    pcm = wave_file(source, 600 * 588)
    cue = tmp_path / "image.cue"
    cue.write_text(
        'FILE "image.wav" WAVE\nTRACK 01 AUDIO\n'
        f"PREGAP 00:{pregap // 75:02d}:{pregap % 75:02d}\n"
        "INDEX 01 00:00:00\nTRACK 02 AUDIO\nINDEX 01 00:04:00\n"
    )
    token = CancellationToken()
    opened = open_cue(cue, token)
    with prepare_disc(opened, token, lambda _: None, directory=tmp_path) as disc:
        assert tuple(t.index_one for t in disc.plan.tracks) == (
            additional,
            300 + additional,
        )
        assert disc.plan.lead_out == 600 + additional
        assert disc.pcm.read_bytes() == bytes((150 + additional) * 2352) + pcm
    assert bool(opened.notices) == (0 < pregap < 150)
