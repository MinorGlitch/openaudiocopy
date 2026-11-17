"""Exercise installed codec tools without system encoders or a physical disc."""

import io
import math
import struct
import wave
from pathlib import Path

import pytest
from openaudiocopy_alac import executable as alac
from openaudiocopy_opus import decoder as opusdec
from openaudiocopy_opus import encoder as opusenc

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.process import run_process


def _pcm(frames: int) -> bytes:
    return b"".join(
        struct.pack(
            "<hh",
            round(20000 * math.sin(index * 0.031)),
            round(15000 * math.sin(index * 0.027)),
        )
        for index in range(frames)
    )


@pytest.mark.parametrize("frames", [1, 47, 588, 44147])
def test_refalac_preserves_pcm_and_partial_packets(tmp_path: Path, frames: int) -> None:
    source = tmp_path / "Песен input.pcm"
    destination = tmp_path / "Песен output.m4a"
    pcm = _pcm(frames)
    source.write_bytes(pcm)
    cancel = CancellationToken()

    run_process(
        (
            str(alac()),
            "--silent",
            "--raw",
            "--raw-format",
            "S16L",
            "--raw-rate",
            "44100",
            "--raw-channels",
            "2",
            "-o",
            str(destination),
            str(source),
        ),
        cancel,
    )
    decoded = bytearray()
    run_process(
        (
            str(alac()),
            "--silent",
            "--decode",
            "--no-dither",
            "-o",
            "-",
            str(destination),
        ),
        cancel,
        stdout_sink=decoded.extend,
    )

    with wave.open(io.BytesIO(decoded)) as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (
            2,
            2,
            44100,
        )
        assert audio.readframes(frames + 4096) == pcm


@pytest.mark.parametrize("frames", [1, 47, 588, 44147])
def test_opus_tools_preserve_duration_at_cd_sample_rate(
    tmp_path: Path, frames: int
) -> None:
    source = tmp_path / "Песен input.pcm"
    destination = tmp_path / "Песен output.opus"
    source.write_bytes(_pcm(frames))
    cancel = CancellationToken()

    run_process(
        (
            str(opusenc()),
            "--quiet",
            "--raw",
            "--raw-bits",
            "16",
            "--raw-rate",
            "44100",
            "--raw-chan",
            "2",
            "--bitrate",
            "160",
            str(source),
            str(destination),
        ),
        cancel,
    )
    decoded = bytearray()
    run_process(
        (
            str(opusdec()),
            "--quiet",
            "--no-dither",
            "--rate",
            "44100",
            str(destination),
            "-",
        ),
        cancel,
        stdout_sink=decoded.extend,
    )

    assert len(decoded) == frames * 4
    if frames > 1:
        assert any(decoded)
