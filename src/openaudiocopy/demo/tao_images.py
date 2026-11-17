"""An ordinary WAV/CUE example with two authored TAO-style silent gaps."""

import tempfile
import wave
from pathlib import Path

import numpy as np

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.outputs.publication import publish_files

SAMPLE_RATE = 44_100
EXAMPLE_FRAMES = 40 * SAMPLE_RATE
EXAMPLE_GAPS = (
    (10 * SAMPLE_RATE, 12 * SAMPLE_RATE),
    (26 * SAMPLE_RATE, 28 * SAMPLE_RATE),
)


def example_pcm(start: int, count: int) -> bytes:
    """Generate a bounded slice; expected gaps are independent authored ranges."""
    if start < 0 or count < 0 or start + count > EXAMPLE_FRAMES or count > 16_384:
        raise ValueError("Choose a bounded example range")
    positions = np.arange(start, start + count, dtype=np.int64)
    left = positions % 20_000 + 1
    right = -(positions % 18_000 + 1)
    pcm = np.column_stack((left, right)).astype("<i2")
    for first, last in EXAMPLE_GAPS:
        pcm[(positions >= first) & (positions < last)] = 0
    return pcm.tobytes()


def write_tao_example(directory: Path, cancel: CancellationToken) -> Path:
    cancel.check()
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".tao-example-", dir=directory
    ) as temporary:
        staging = Path(temporary)
        audio = staging / "TAO example.wav"
        with wave.open(str(audio), "wb") as writer:
            writer.setparams((2, 2, SAMPLE_RATE, 0, "NONE", ""))
            for start in range(0, EXAMPLE_FRAMES, 16_384):
                cancel.check()
                writer.writeframesraw(
                    example_pcm(start, min(16_384, EXAMPLE_FRAMES - start))
                )
        cue = staging / "TAO example.cue"
        cue.write_text(
            'TITLE "TAO gap removal example"\n'
            'PERFORMER "OpenAudioCopy"\n'
            'FILE "TAO example.wav" WAVE\n'
            "  TRACK 01 AUDIO\n"
            '    TITLE "First passage"\n'
            "    INDEX 01 00:00:00\n"
            "  TRACK 02 AUDIO\n"
            '    TITLE "Second passage"\n'
            "    INDEX 01 00:12:00\n"
            "  TRACK 03 AUDIO\n"
            '    TITLE "Third passage"\n'
            "    INDEX 01 00:28:00\n",
            encoding="utf-8",
        )
        publish_files(
            ((audio, directory / audio.name), (cue, directory / cue.name)), cancel
        )
    return directory / cue.name
