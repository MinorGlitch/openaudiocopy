"""Complete, bounded WAV/FLAC decoding in the source's own integer PCM format."""

import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.pcm import PcmFormat
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.process import run_process

from .wave import data_size

BLOCK_FRAMES = 16384
UNSIGNED_8_TO_SIGNED = bytes(n ^ 128 for n in range(256))


@dataclass(frozen=True, slots=True)
class NativePcmFile:
    path: Path
    format: PcmFormat
    frames: int
    identity: tuple[int, int, int, int]

    @classmethod
    def inspect(cls, path: Path) -> NativePcmFile:
        path = path.resolve(strict=True)
        stat = path.stat()
        if path.suffix.lower() == ".flac":
            metadata = read_metadata(path)
            pcm_format, frames = metadata.format, metadata.frames
            if not frames:
                raise ValueError("The FLAC file has no declared audio length")
        elif path.suffix.lower() in (".wav", ".wave"):
            with path.open("rb") as stream:
                with wave.open(stream, "rb") as audio:
                    pcm_format = PcmFormat(
                        sample_rate=audio.getframerate(),
                        channels=audio.getnchannels(),
                        bits_per_sample=audio.getsampwidth() * 8,
                    )
                    frames = audio.getnframes()
                stream.seek(0)
                size = data_size(
                    stream, stat.st_size, frame_bytes=pcm_format.frame_bytes
                )
                if size != frames * pcm_format.frame_bytes:
                    raise ValueError("The WAV audio length is inconsistent")
        else:
            raise ValueError("CD-quality import conversion supports WAV and FLAC")

        result = cls(
            path=path,
            format=pcm_format,
            frames=frames,
            identity=(stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns),
        )
        result.check_identity()
        return result

    def check_identity(self) -> None:
        stat = self.path.stat()
        if (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns) != self.identity:
            raise ValueError("The source file changed after it was selected")

    def stream(
        self, cancel: CancellationToken, consume: Callable[[bytes], None]
    ) -> None:
        """Return signed little-endian samples, checking the complete stream."""
        self.check_identity()
        cancel.check()
        if self.format.bits_per_sample not in (8, 16, 24, 32):
            raise ValueError("Import conversion supports 8-, 16-, 24- and 32-bit PCM")

        pending = bytearray()
        received = 0
        width = self.format.frame_bytes

        def accept(block: bytes) -> None:
            nonlocal received
            pending.extend(block)
            size = len(pending) // width * width
            received += size // width
            if received > self.frames:
                raise ValueError("Decoded audio exceeds the declared length")
            for first in range(0, size, BLOCK_FRAMES * width):
                cancel.check()
                consume(bytes(pending[first : min(size, first + BLOCK_FRAMES * width)]))
            del pending[:size]

        if self.path.suffix.lower() == ".flac":
            from openaudiocopy_flac import executable

            # No --skip/--until: the decoder must check the whole-stream MD5.
            run_process(
                (
                    str(executable()),
                    "--decode",
                    "--silent",
                    "--stdout",
                    "--force-raw-format",
                    "--endian=little",
                    "--sign=signed",
                    "--",
                    str(self.path),
                ),
                cancel,
                stdout_sink=accept,
            )
        else:
            with wave.open(str(self.path), "rb") as audio:
                while block := audio.readframes(BLOCK_FRAMES):
                    cancel.check()
                    if self.format.bits_per_sample == 8:
                        block = block.translate(UNSIGNED_8_TO_SIGNED)
                    accept(block)

        if pending or received != self.frames:
            raise ValueError("Decoded audio is shorter than the declared length")
        cancel.check()
        self.check_identity()
