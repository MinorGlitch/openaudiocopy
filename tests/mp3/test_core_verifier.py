"""Independent long-file range and low-bitrate preflight regressions."""

import math
import struct
from pathlib import Path

import pytest
from splitting.test_split import write_audio

from openaudiocopy.application.conversion.model import ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import (
    AudioTags,
    BitrateMode,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.encoding.mp3 import Mp3Adapter

from .test_codec import decode


def _audio() -> bytes:
    return b"".join(
        struct.pack(
            "<hh",
            int(18000 * math.sin(i * 0.133) + 7000 * math.sin(i * 0.017)),
            int(14000 * math.sin(i * 0.021) + 11000 * math.cos(i * 0.213)),
        )
        for i in range(44100 * 3)
    )


@pytest.mark.parametrize(
    "settings",
    [
        Mp3Settings(vbr_quality=9),
        Mp3Settings(vbr_quality=0),
        Mp3Settings(mode=BitrateMode.ABR, bitrate_kbps=32),
        Mp3Settings(mode=BitrateMode.CBR, bitrate_kbps=64),
    ],
)
def test_addressed_decode_matches_full_decode_beyond_initial_frames(
    tmp_path: Path, settings: Mp3Settings
) -> None:
    pcm = _audio()
    raw = tmp_path / "source.pcm"
    raw.write_bytes(pcm)
    checksums = PcmChecksums()
    checksums.update(pcm)
    preset = OutputPreset(identifier="mp3", settings=settings)
    output = tmp_path / "audio.mp3"
    token = CancellationToken()
    Mp3Adapter.encode(
        raw,
        output,
        checksums.digest(),
        prepare_metadata(AudioTags(), preset),
        preset,
        Mp3Adapter.resolve(preset, token),
        token,
        lambda *_: None,
    )
    full = decode(output)
    for start in (44100, 44101, 88000, 110000):
        end = min(44100 * 3, start + 4000)
        assert decode(output, start, end) == full[start * 4 : end * 4], start


@pytest.mark.parametrize("bitrate", [32, 40, 48, 56])
def test_unavailable_gapless_cbr_is_refused_before_queueing(
    tmp_path: Path, bitrate: int
) -> None:
    source = tmp_path / "source.wav"
    write_audio(source, _audio())
    with pytest.raises(ValueError):
        preset = OutputPreset(
            identifier="mp3",
            settings=Mp3Settings(mode=BitrateMode.CBR, bitrate_kbps=bitrate),
        )
        prepare_conversion(
            (source,),
            tmp_path,
            ConversionOptions((preset,)),
            CancellationToken(),
        )
    assert not list(tmp_path.glob("Converted audio-*"))
