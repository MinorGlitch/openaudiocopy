"""Small offline comparison files made from the virtual album's ordinary PCM."""

import shutil
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import EncoderMetadata

from .audio import AlbumPcm
from .catalog import Album


def create_examples(parent: Path, album: Album, cancel: CancellationToken) -> Path:
    """Create a new folder, leaving existing user files untouched on every path."""
    cancel.check()
    directory = Path(tempfile.mkdtemp(prefix="comparison-examples-", dir=parent))
    try:
        _write_examples(directory, album, cancel)
        cancel.check()
        return directory
    except BaseException:
        shutil.rmtree(directory)
        raise


def _write_examples(directory: Path, album: Album, cancel: CancellationToken) -> None:
    source = AlbumPcm(album.layout)
    origin = album.layout.tracks[0].start * 588
    frames = 8 * 44100

    def original(start: int, count: int) -> bytes:
        return source.read(SampleFramePosition(origin + start), SampleFrameCount(count))

    def shifted(start: int, count: int) -> bytes:
        padding = min(count, max(0, 47 - start))
        return bytes(padding * 4) + original(max(0, start - 47), count - padding)

    def damaged(start: int, count: int) -> bytes:
        audio = bytearray(original(start, count))
        for frame in range(max(start, 40000), min(start + count, 40010)):
            audio[(frame - start) * 4] ^= 1
        return bytes(audio)

    def write(name: str, length: int, read: Callable[[int, int], bytes]) -> None:
        path = directory / name
        with wave.open(str(path), "wb") as output:
            output.setparams((2, 2, 44100, length, "NONE", "not compressed"))
            for start in range(0, length, 8192):
                cancel.check()
                output.writeframesraw(read(start, min(8192, length - start)))

    write("original.wav", frames, original)
    write("shifted-plus-47.wav", frames + 47, shifted)
    write("damaged.wav", frames, damaged)
    write("shortened.wav", frames - 1176, original)
    write("silence.wav", 44100, lambda _start, count: bytes(count * 4))

    preset = OutputPreset()
    encoder = resolve_encoder(preset, cancel)
    with tempfile.TemporaryDirectory(prefix=".encoding-", dir=directory) as work:
        work_path = Path(work)
        for name, destination in (
            ("original.wav", "identical.flac"),
            ("silence.wav", "silence.flac"),
        ):
            raw = work_path / "input.pcm"
            checksums = PcmChecksums()
            with wave.open(str(directory / name), "rb") as audio, raw.open("wb") as pcm:
                while block := audio.readframes(8192):
                    cancel.check()
                    pcm.write(block)
                    checksums.update(block)
            encoded = work_path / destination
            encode_flac(
                raw,
                encoded,
                checksums.digest(),
                EncoderMetadata((("COMMENT", "Offline comparison example"),)),
                preset,
                encoder,
                cancel,
                lambda *_: None,
            )
            encoded.rename(directory / destination)

    (directory / "README.txt").write_text(
        "OpenAudioCopy comparison examples\n\n"
        "Use Tools > Compare WAVs. Both WAV and FLAC are supported.\n"
        "Compare original.wav with each of these second files:\n"
        "  identical.flac: identical PCM, despite a different container and tags.\n"
        "  shifted-plus-47.wav: +47 samples; exact overlap, "
        "47 unmatched leading samples.\n"
        "  damaged.wav: ten differing samples at positions 40000 through 40009.\n"
        "  shortened.wav: exact overlap, "
        "1176 unmatched samples at the original's end.\n\n"
        "Compare silence.wav with silence.flac: identical PCM; offset not determined "
        "because there is insufficient distinctive audio.\n"
        "These eight-second clips use the virtual album's generated audio.\n"
        "Expectations are fixed by the authored edits, not by the comparison engine.\n",
        encoding="utf-8",
    )
