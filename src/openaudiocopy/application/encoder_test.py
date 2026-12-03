"""EAC's Test Encoder: compress a few seconds of music with sample information.

The run uses the preset's own command line, so a missing quote or option
shows up in the encoder's output before a whole CD is extracted.
"""

import math
import shutil
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import CommandSettings, OutputPreset
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.command import SOURCE_NAME, command_line, resolve, run
from openaudiocopy.outputs.wave import write_wave

SECONDS = 5
SAMPLE_RATE = 44100

# The sample information EAC's Filename page uses for its example.
SAMPLE_FIELDS = {
    "title": "Dancing Queen",
    "artist": "ABBA",
    "composer": "B. Andersson",
    "albumtitle": "Number Ones",
    "albumartist": "ABBA",
    "albumcomposer": "B. Andersson",
    "albuminterpret": "ABBA",
    "year": "2006",
    "genre": "Pop",
    "comment": "OpenAudioCopy encoder test",
    "cddbid": "00000000",
    "tracknr1": "3",
    "tracknr2": "03",
    "tracknr3": "003",
    "numtracks": "18",
    "cdnumber": "1",
    "totalcds": "1",
}


@dataclass(frozen=True, slots=True)
class EncoderTest:
    command_line: str
    output: str
    exit_code: int
    # From the written file's size; None when no file was written.
    average_bitrate_kbps: int | None


def _music() -> bytes:
    """Two quiet tones, so the encoder has something to compress."""
    frames = []
    for index in range(SECONDS * SAMPLE_RATE):
        time = index / SAMPLE_RATE
        left = 0.2 * math.sin(2 * math.pi * 440 * time)
        right = 0.2 * math.sin(2 * math.pi * 554.37 * time)
        frames.append(struct.pack("<hh", int(left * 32767), int(right * 32767)))
    return b"".join(frames)


def run_encoder_test(preset: OutputPreset, cancel: CancellationToken) -> EncoderTest:
    if not isinstance(preset.settings, CommandSettings):
        raise ValueError("Only a command-line encoder can be tested")
    identity = resolve(preset, cancel)
    work = Path(tempfile.mkdtemp(prefix="oac-encoder-test-"))
    try:
        audio = _music()
        pcm = work / "audio.pcm"
        pcm.write_bytes(audio)
        digest = PcmChecksums()
        digest.update(audio)
        source = work / SOURCE_NAME
        write_wave(pcm, source, digest.digest(), cancel, lambda _done: None)
        destination = work / ("Dancing Queen." + preset.settings.extension)
        fields = SAMPLE_FIELDS | {"trackcrc": digest.digest().crc32.upper()}
        test = OutputPreset(
            identifier=preset.identifier,
            name=preset.name,
            executable=preset.executable,
            write_tags=preset.write_tags,
            embed_cover=False,
            settings=CommandSettings(
                scheme=preset.settings.scheme,
                extension=preset.settings.extension,
                arguments=preset.settings.arguments,
                bitrate_kbps=preset.settings.bitrate_kbps,
                high_quality=preset.settings.high_quality,
                crc=preset.settings.crc,
                # The test reports the exit code instead of stopping on it.
                check_exit_code=False,
            ),
        )
        arguments, result = run(
            test, identity, source, destination, fields, None, cancel
        )
        output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        bitrate = None
        if destination.is_file() and destination.stat().st_size:
            bitrate = round(destination.stat().st_size * 8 / SECONDS / 1000)
        return EncoderTest(
            command_line=command_line(arguments),
            output=output.strip(),
            exit_code=result.exit_code,
            average_bitrate_kbps=bitrate,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
