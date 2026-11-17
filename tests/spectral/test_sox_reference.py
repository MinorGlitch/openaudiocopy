"""Optional comparison with the real SoX CLI, never a runtime dependency."""

import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest
from PIL import Image

from openaudiocopy.core.spectral import sox_palette


@pytest.mark.skipif(
    shutil.which("sox") is None, reason="SoX reference CLI not installed"
)
def test_default_sox_palette_and_interior_tone_level(tmp_path: Path) -> None:
    executable = shutil.which("sox")
    assert executable is not None
    source = tmp_path / "tone.wav"
    output = tmp_path / "sox.png"
    pcm = b"".join(
        struct.pack("<hh", round(16384 * math.sin(2 * math.pi * 32 * n / 256)), 0)
        for n in range(44100)
    )
    with wave.open(str(source), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    subprocess.run(
        [
            executable,
            str(source),
            "-n",
            "spectrogram",
            "-r",
            "-x",
            "512",
            "-y",
            "129",
            "-z",
            "120",
            "-o",
            str(output),
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )

    with Image.open(output) as image:
        palette = image.getpalette()
        assert palette is not None
        expected = [value for rgb in sox_palette() for value in rgb]
        assert palette[12 : 12 + len(expected)] == expected
        # SoX reserves four entries for annotation colours. The bin-centered
        # half-scale sine is -6.0206 dBFS, using spectral palette entry 237.
        assert image.getpixel((256, 96)) == 4 + 237
