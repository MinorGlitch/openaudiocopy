from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.audiofiles.mp4_structure import inspect_alac
from openaudiocopy.audiofiles.opus import inspect_opus
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    OpusMode,
    OpusSettings,
    OutputPreset,
)
from openaudiocopy.encoding.adapter import adapter_for
from openaudiocopy.encoding.process import EncoderError

from .helpers import decode, encode, pcm

ALAC = OutputPreset(identifier="alac", name="ALAC", settings=AlacSettings())
OPUS = OutputPreset(identifier="opus", name="Opus", settings=OpusSettings())


@pytest.mark.parametrize("preset", [ALAC, OPUS], ids=["alac", "opus"])
@pytest.mark.parametrize("frames", [1, 47, 588, 44147])
def test_adapters_validate_short_and_partial_packets(
    tmp_path: Path, preset: OutputPreset, frames: int
) -> None:
    path = tmp_path / ("Песен" + preset.extension)
    original = pcm(frames)
    result = encode(path, preset, original)
    actual = decode(path)
    assert result.source_frames == result.decoded.frames == frames
    assert len(actual) == len(original)
    if preset.lossless:
        assert result.kind == ValidationKind.IDENTICAL_PCM
        assert actual == original
        assert inspect_alac(path).frames == frames
    else:
        assert result.kind == ValidationKind.LOSSY_AUDIO
        assert result.encoded_sample_rate == 48000
        assert result.encoded_frames == (frames * 48000 + 44099) // 44100
        assert result.encoder_delay == inspect_opus(path).delay


@pytest.mark.parametrize("preset", [ALAC, OPUS], ids=["alac", "opus"])
def test_addressed_decoding_matches_full_decode(
    tmp_path: Path, preset: OutputPreset
) -> None:
    path = tmp_path / ("audio" + preset.extension)
    encode(path, preset, pcm())
    entire = decode(path)
    for start, end in ((0, 1), (47, 588), (4095, 4105), (44100, 44147)):
        assert decode(path, start, end) == entire[start * 4 : end * 4]


@pytest.mark.parametrize("mode", list(OpusMode))
def test_opus_bitrate_modes_keep_gapless_length(tmp_path: Path, mode: OpusMode) -> None:
    preset = replace(
        OPUS, settings=OpusSettings(mode=mode, bitrate_kbps=96, complexity=3)
    )
    result = encode(tmp_path / "audio.opus", preset, pcm(44444))
    assert result.decoded.frames == 44444


@pytest.mark.parametrize("preset", [ALAC, OPUS], ids=["alac", "opus"])
def test_user_selected_encoder_is_recorded_and_checked(
    tmp_path: Path, preset: OutputPreset
) -> None:
    token = CancellationToken()
    adapter = adapter_for(preset)
    bundled = adapter.resolve(preset, token)
    selected = replace(preset, executable=str(bundled.executable))
    resolved = adapter.resolve(selected, token)
    assert not resolved.bundled and resolved.sha256 == bundled.sha256
    assert (
        encode(
            tmp_path / ("audio" + preset.extension), selected, pcm(588)
        ).decoded.frames
        == 588
    )
    with pytest.raises(EncoderError, match="absolute"):
        adapter.resolve(replace(preset, executable="relative-encoder"), token)
