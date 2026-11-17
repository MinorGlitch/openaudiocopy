"""File splitting compared with independently addressed PCM, without a drive."""

import hashlib
import json
import wave
from pathlib import Path

import pytest
from core.test_normalization import reference_normalize
from core.test_silence_trimming import reference_trim
from encoding.helpers import decode

from openaudiocopy.application.splitting.job import run_split
from openaudiocopy.application.splitting.model import SplitOptions, SplitProgress
from openaudiocopy.application.splitting.prepare import prepare_split
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.cue.parser import parse_cue
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.processing import PcmProcessing
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import EncoderMetadata

PCM = b"".join(bytes((sector, 0, 250 - sector, 0)) * 588 for sector in range(12))
CUE = """REM GENRE "Rock"
REM GENRE "Alternative"
TITLE "An album"
PERFORMER "An artist"
FILE "image.wav" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    ISRC GBABC2600001
    INDEX 00 00:00:00
    INDEX 01 00:00:02
    INDEX 02 00:00:04
  TRACK 02 AUDIO
    TITLE "Second"
    INDEX 00 00:00:06
    INDEX 01 00:00:08
    INDEX 02 00:00:10
"""
EXPECTED = {
    SplitMode.WITH_GAPS: [(2, 8), (8, 12)],
    SplitMode.CORRECTED: [(0, 6), (6, 12)],
    SplitMode.WITHOUT_GAPS: [(2, 6), (8, 12)],
    SplitMode.INDICES: [(0, 2), (2, 4), (4, 6), (6, 8), (8, 10), (10, 12)],
}


def write_audio(path: Path, pcm: bytes, tags: tuple[tuple[str, str], ...] = ()) -> None:
    if path.suffix == ".flac":
        raw = path.with_suffix(".pcm")
        raw.write_bytes(pcm)
        digest = PcmChecksums()
        digest.update(pcm)
        token = CancellationToken()
        preset = OutputPreset()
        encode_flac(
            raw,
            path,
            digest.digest(),
            EncoderMetadata(tags),
            preset,
            resolve_encoder(preset, token),
            token,
            lambda *_: None,
        )
        raw.unlink()
        return
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)


def read_audio(path: Path) -> bytes:
    if path.suffix == ".flac":
        return decode(path)
    with wave.open(str(path), "rb") as stream:
        return stream.readframes(stream.getnframes())


def fixture(
    tmp_path: Path, arrangement: str, flac: bool = False, tail: bytes = b""
) -> Path:
    suffix = ".flac" if flac else ".wav"
    cue = CUE.replace("image.wav", "image" + suffix)
    if arrangement == "single":
        write_audio(tmp_path / ("image" + suffix), PCM + tail)
    else:
        split = 8 if arrangement == "noncompliant" else 6
        write_audio(tmp_path / ("image" + suffix), PCM[: split * 2352])
        write_audio(tmp_path / ("second" + suffix), PCM[split * 2352 :] + tail)
        if arrangement == "noncompliant":
            cue = cue.replace(
                "    INDEX 01 00:00:08",
                f'FILE "second{suffix}" WAVE\n    INDEX 01 00:00:00',
            ).replace("INDEX 02 00:00:10", "INDEX 02 00:00:02")
        else:
            cue = (
                cue.replace(
                    "  TRACK 02 AUDIO", f'FILE "second{suffix}" WAVE\n  TRACK 02 AUDIO'
                )
                .replace("INDEX 00 00:00:06", "INDEX 00 00:00:00")
                .replace("INDEX 01 00:00:08", "INDEX 01 00:00:02")
                .replace("INDEX 02 00:00:10", "INDEX 02 00:00:04")
            )
    path = tmp_path / "album.cue"
    path.write_text(cue)
    return path


@pytest.mark.parametrize("mode", list(SplitMode))
@pytest.mark.parametrize("arrangement", ["single", "corrected", "noncompliant"])
@pytest.mark.parametrize("compressed", [False, True])
def test_all_gap_modes_and_file_arrangements(
    tmp_path: Path, mode: SplitMode, arrangement: str, compressed: bool
) -> None:
    cue = fixture(tmp_path, arrangement, flac=compressed)
    source_hashes = {
        path: hashlib.sha256(path.read_bytes()).digest() for path in tmp_path.iterdir()
    }
    options = SplitOptions(mode, encodings=(OutputPreset(),) if compressed else ())
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, options, token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    expected = [PCM[start * 2352 : end * 2352] for start, end in EXPECTED[mode]]
    assert [read_audio(output.path) for output in result.outputs] == expected
    assert len(result.cue_sheets) == 1
    rewritten = parse_cue(result.cue_sheets[0].read_bytes())
    assert len(rewritten.tracks) == 2
    assert tuple(tag for tag in rewritten.tracks[0].tags if tag[0] == "ISRC") == (
        ("ISRC", "GBABC2600001"),
    )
    assert rewritten.tags == (
        ("GENRE", "Rock"),
        ("GENRE", "Alternative"),
        ("ALBUM", "An album"),
        ("ALBUMARTIST", "An artist"),
    )
    assert all(
        hashlib.sha256(path.read_bytes()).digest() == digest
        for path, digest in source_hashes.items()
    )
    assert not tuple(result.directory.glob(".work-*"))
    assert not tuple(result.directory.rglob("*.pcm"))
    report = json.loads((result.directory / "split.json").read_text())
    assert report["format"] == "openaudiocopy-cue-split"
    assert "drive" not in report


@pytest.mark.parametrize("mode", list(SplitMode))
def test_partial_final_sector_is_preserved(tmp_path: Path, mode: SplitMode) -> None:
    tail = bytes.fromhex("aabbccdd") * 3
    cue = fixture(tmp_path, "single", tail=tail)
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, SplitOptions(mode), token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    start, end = EXPECTED[mode][-1]
    assert read_audio(result.outputs[-1].path) == PCM[start * 2352 : end * 2352] + tail


def test_declared_gaps_do_not_invent_audio(tmp_path: Path) -> None:
    path = tmp_path / "album.cue"
    path.write_text(
        'FILE "a.wav" WAVE\n TRACK 01 AUDIO\n PREGAP 00:02:00\n'
        " INDEX 01 00:00:00\n POSTGAP 00:01:00\n"
    )
    write_audio(tmp_path / "a.wav", PCM)
    token = CancellationToken()
    plan = prepare_split(path, tmp_path, SplitOptions(SplitMode.CORRECTED), token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert read_audio(result.outputs[0].path) == PCM
    assert plan.warnings
    doc = parse_cue(result.cue_sheets[0].read_bytes())
    assert (doc.tracks[0].pregap, doc.tracks[0].postgap) == (150, 75)


def test_trimming_and_normalization_share_the_file_pipeline(tmp_path: Path) -> None:
    cue = tmp_path / "album.cue"
    cue.write_text('FILE "a.wav" WAVE\n TRACK 01 AUDIO\n INDEX 01 00:00:00\n')
    pcm = bytes(2352) + PCM + bytes(2352)
    write_audio(tmp_path / "a.wav", pcm)
    options = SplitOptions(
        SplitMode.WITH_GAPS,
        processing=PcmProcessing(
            normalization=NormalizationSettings(enabled=True), trim_silence=True
        ),
        create_cue=False,
    )
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, options, token)
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert read_audio(result.outputs[0].path) == reference_normalize(
        reference_trim(pcm)[0]
    )
    assert result.outputs[0].processing is not None
    assert result.outputs[0].processing.trim.leading_frames == 588


@pytest.mark.parametrize("stage", ["Checking source", "Splitting", "Writing WAV"])
def test_cancellation_keeps_inputs_and_no_partial_outputs(
    tmp_path: Path, stage: str
) -> None:
    cue = fixture(tmp_path, "single")
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, SplitOptions(SplitMode.INDICES), token)

    def progress(event: SplitProgress) -> None:
        if event.stage == stage:
            token.cancel()

    result = run_split(plan, token, progress)
    assert result.status == "Cancelled", result.error
    assert not result.outputs and not result.cue_sheets
    assert read_audio(tmp_path / "image.wav") == PCM
    assert not tuple(result.directory.glob(".work-*"))


def test_source_change_and_truncation_fail_before_publication(tmp_path: Path) -> None:
    cue = fixture(tmp_path, "single")
    token = CancellationToken()
    plan = prepare_split(cue, tmp_path, SplitOptions(SplitMode.CORRECTED), token)
    path = tmp_path / "image.wav"
    path.write_bytes(path.read_bytes()[:-4])
    result = run_split(plan, token)
    assert result.status == "Failed" and not result.outputs
    assert not result.directory.exists()
    with pytest.raises(ValueError, match="truncated"):
        prepare_split(cue, tmp_path, SplitOptions(SplitMode.CORRECTED), token)
    assert not result.directory.exists()


def test_file_metadata_fills_unknown_cue_names_and_disc_naming(tmp_path: Path) -> None:
    from openaudiocopy.core.models.naming import NamingSettings
    from openaudiocopy.encoding.metadata import read_metadata

    write_audio(
        tmp_path / "first.flac",
        PCM[: 6 * 2352],
        (
            ("ALBUM", "Shared album"),
            ("DISCNUMBER", "2/3"),
            ("TITLE", "File First"),
            ("ARTIST", "First artist"),
        ),
    )
    write_audio(
        tmp_path / "second.flac",
        PCM[6 * 2352 :],
        (
            ("TITLE", "File Second"),
            ("ARTIST", "Second artist"),
        ),
    )
    cue = tmp_path / "album.cue"
    cue.write_text(
        'FILE "first.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
        'FILE "second.flac" WAVE\nTRACK 02 AUDIO\nINDEX 01 00:00:00\n'
    )
    token = CancellationToken()
    plan = prepare_split(
        cue,
        tmp_path,
        SplitOptions(
            SplitMode.WITH_GAPS,
            naming=NamingSettings(folder="%cdnumber% of %totalcds% - %albumtitle%"),
            encodings=(OutputPreset(),),
        ),
        token,
    )
    assert plan.directory.name == "2 of 3 - Shared album"
    result = run_split(plan, token)
    assert result.status == "Completed", result.error
    assert [p.path.name for p in result.outputs] == [
        "01 - File First.flac",
        "02 - File Second.flac",
    ]
    assert ("ARTIST", "First artist") in read_metadata(result.outputs[0].path).tags
    assert ("ARTIST", "Second artist") in read_metadata(result.outputs[1].path).tags
