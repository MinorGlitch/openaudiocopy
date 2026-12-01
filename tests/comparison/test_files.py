"""Compare complete decoded audio, including decoder failures and lifetime."""

import hashlib
import threading
from pathlib import Path

import pytest
from support.audio import write_audio
from support.comparison import pcm

from openaudiocopy.application.comparison import (
    CompareProgress,
    audition_region,
    compare_files,
)
from openaudiocopy.audiofiles.blocks import audio_blocks
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.comparison.model import CompareOptions, OffsetStatus
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.encoding.process import EncoderError


@pytest.mark.parametrize(
    "extensions", [("wav", "wav"), ("wav", "flac"), ("flac", "wav"), ("flac", "flac")]
)
@pytest.mark.parametrize("chunk", [31, 8192])
def test_formats_tags_and_input_preservation(
    tmp_path: Path, extensions: tuple[str, str], chunk: int
) -> None:
    a, b = (
        tmp_path / f"{name}.{ext}" for name, ext in zip("ab", extensions, strict=True)
    )
    audio = pcm(19000)
    write_audio(a, audio, (("TITLE", "First"),))
    write_audio(b, audio, (("TITLE", "Other title"), ("COMMENT", "Different tags")))
    before = {p: hashlib.sha256(p.read_bytes()).digest() for p in (a, b)}
    progress = []
    result = compare_files(
        a, b, CompareOptions(chunk_frames=chunk), CancellationToken(), progress.append
    )
    assert result.exact.identical
    assert result.exact.compared_frames == 19000
    assert result.offset.frames == 0
    assert result.aligned is None
    assert progress[-1].done == progress[-1].total == 38000
    assert before == {p: hashlib.sha256(p.read_bytes()).digest() for p in (a, b)}


@pytest.mark.parametrize("reverse", [False, True])
def test_shift_damage_truncation_and_corresponding_audition(
    tmp_path: Path, reverse: bool
) -> None:
    audio = pcm(19000)
    changed = bytearray(audio[: -31 * 4])
    changed[40:44] = b"bad!"
    a, b = tmp_path / "first.wav", tmp_path / "second.flac"
    write_audio(a, audio)
    write_audio(b, pcm(47, seed=9) + changed)
    if reverse:
        a, b = b, a
    result = compare_files(a, b, CompareOptions(), CancellationToken())
    assert not result.exact.identical
    assert result.offset.frames == (-47 if reverse else 47)
    aligned = result.aligned
    assert aligned is not None
    assert aligned.mismatched_frames == 1
    assert aligned.compared_frames == 18969
    assert (aligned.first_unmatched, aligned.second_unmatched) == (
        (47, 31) if reverse else (31, 47)
    )
    paired = next(r for r in aligned.regions if r.first and r.second)
    first = audition_region(result, paired, second=False, context=100, limit=400)
    second = audition_region(result, paired, second=True, context=100, limit=400)
    assert first is not None and second is not None
    assert second.start - first.start == result.offset.frames
    assert second.frames == first.frames == 111
    prefix = aligned.regions[0]
    assert audition_region(result, prefix, second=reverse) is None


@pytest.mark.parametrize(
    "stage",
    ["Checking sample offset", "Comparing complete audio", "Comparing aligned audio"],
)
def test_cancellation_releases_all_decoders(tmp_path: Path, stage: str) -> None:
    a, b = tmp_path / "a.flac", tmp_path / "b.flac"
    audio = pcm(100000)
    write_audio(a, audio)
    write_audio(b, pcm(47, seed=4) + audio)
    cancel = CancellationToken()

    def update(event: CompareProgress) -> None:
        if event.stage == stage and event.done > 0:
            cancel.cancel()

    with pytest.raises(JobCancelled):
        compare_files(a, b, CompareOptions(), cancel, update)
    assert not [t for t in threading.enumerate() if t.name == "audio-file-reader"]


def test_input_mutation_never_returns_a_completed_result(tmp_path: Path) -> None:
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    write_audio(a, pcm(1000))
    write_audio(b, pcm(1000))

    def update(event: CompareProgress) -> None:
        if event.stage == "Comparing complete audio" and event.done == 0:
            b.write_bytes(b.read_bytes() + b"changed")

    with pytest.raises(ValueError, match="changed"):
        compare_files(a, b, CompareOptions(), CancellationToken(), update)


@pytest.mark.parametrize("extra", [1, 2, 3])
def test_declared_partial_wav_frames_fail(tmp_path: Path, extra: int) -> None:
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    write_audio(a, pcm(1000))
    write_audio(b, pcm(1000))
    data = bytearray(b.read_bytes())
    data[40:44] = (4000 + extra).to_bytes(4, "little")
    b.write_bytes(data)
    with pytest.raises(ValueError):
        compare_files(a, b, CompareOptions(), CancellationToken())


def test_full_flac_md5_failure_propagates_even_when_pcm_matches(tmp_path: Path) -> None:
    a, b = tmp_path / "a.wav", tmp_path / "b.flac"
    write_audio(a, pcm(1000))
    write_audio(b, pcm(1000))
    data = bytearray(b.read_bytes())
    # STREAMINFO is first; its final sixteen bytes carry the whole-stream MD5.
    data[26] ^= 1
    b.write_bytes(data)
    with pytest.raises(EncoderError, match="MD5"):
        compare_files(a, b, CompareOptions(detect_offset=False), CancellationToken())
    assert not [t for t in threading.enumerate() if t.name == "audio-file-reader"]


@pytest.mark.parametrize("suffix", ["wav", "flac"])
def test_reader_early_exit_stops_a_backpressured_producer(
    tmp_path: Path, suffix: str
) -> None:
    path = tmp_path / f"input.{suffix}"
    write_audio(path, pcm(100000))
    with audio_blocks(FileSource.inspect(path), CancellationToken()) as blocks:
        assert next(blocks)
    assert not [t for t in threading.enumerate() if t.name == "audio-file-reader"]


def test_silence_exactness_is_separate_from_offset_results(tmp_path: Path) -> None:
    a, b = tmp_path / "a.wav", tmp_path / "b.flac"
    write_audio(a, bytes(4000))
    write_audio(b, bytes(4000))
    result = compare_files(a, b, CompareOptions(), CancellationToken())
    assert result.exact.identical
    assert result.offset.status == OffsetStatus.INCONCLUSIVE
    assert result.aligned is None


@pytest.mark.parametrize("frames", [0, 37])
def test_valid_empty_wave_comparison_and_unmatched_audio(
    tmp_path: Path, frames: int
) -> None:
    a, b = tmp_path / "empty.wav", tmp_path / "other.wav"
    write_audio(a, b"")
    write_audio(b, pcm(frames))
    for first, second in ((a, b), (b, a)):
        result = compare_files(first, second, CompareOptions(), CancellationToken())
        assert result.exact.identical == (frames == 0)
        assert result.exact.compared_frames == result.exact.mismatched_frames == 0
        assert result.exact.first_unmatched + result.exact.second_unmatched == frames
        assert result.offset.status == OffsetStatus.INCONCLUSIVE


def test_unknown_flac_length_is_not_mistaken_for_an_empty_file(tmp_path: Path) -> None:
    a, b = tmp_path / "a.wav", tmp_path / "b.flac"
    write_audio(a, b"")
    write_audio(b, pcm(1000))
    data = bytearray(b.read_bytes())
    packed = int.from_bytes(data[18:26], "big")
    data[18:26] = (packed & ~((1 << 36) - 1)).to_bytes(8, "big")
    b.write_bytes(data)
    with pytest.raises(ValueError, match="no declared audio length"):
        compare_files(a, b, CompareOptions(), CancellationToken())
