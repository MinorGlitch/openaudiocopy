"""Bounded, addressed audio file input for playback and file processing."""

import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.pcm import PcmFormat, require_cd_pcm
from openaudiocopy.core.models.units import FRAME_BYTES, SampleRange
from openaudiocopy.core.pcm.emphasis_tags import regions_from_tags
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.process import run_process

from .wave import data_size


@dataclass(frozen=True, slots=True)
class FileSource:
    path: Path
    frames: int
    identity: tuple[int, int, int, int]

    def emphasis_regions(self, cancel: CancellationToken) -> tuple[EmphasisRegion, ...]:
        return regions_from_tags(self.playback_tags(cancel), self.frames)

    def playback_tags(self, cancel: CancellationToken) -> AudioTags:
        from .metadata import read_file_metadata

        cancel.check()
        self.check_identity()
        tags = read_file_metadata(self.path).tags
        cancel.check()
        self.check_identity()
        return tags

    @classmethod
    def inspect(cls, path: Path, cancel: CancellationToken | None = None) -> FileSource:
        path = path.resolve(strict=True)
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        if path.suffix.lower() == ".flac":
            metadata = read_metadata(path)
            require_cd_pcm(metadata.format)
            frames = metadata.frames
            # Zero in STREAMINFO can mean unknown length, not an empty stream.
            # Addressed reads require a known extent; never infer silence or EOF.
            if frames == 0:
                raise ValueError("The FLAC file has no declared audio length")
        elif path.suffix.lower() == ".mp3":
            from .mp3 import inspect_mp3

            frames = inspect_mp3(path, cancel).frames
        elif path.suffix.lower() == ".m4a":
            from .mp4_structure import inspect_alac

            frames = inspect_alac(path, cancel).frames
        elif path.suffix.lower() == ".opus":
            from .opus import inspect_opus

            frames = inspect_opus(path, cancel).frames
        else:
            frames = cls._wave_frames(path, stat.st_size)
        return cls(path, frames, identity)

    @staticmethod
    def _wave_frames(path: Path, size: int) -> int:
        with path.open("rb") as stream:
            try:
                with wave.open(stream, "rb") as audio:
                    require_cd_pcm(
                        PcmFormat(
                            sample_rate=audio.getframerate(),
                            channels=audio.getnchannels(),
                            bits_per_sample=audio.getsampwidth() * 8,
                        )
                    )
                    frames = audio.getnframes()
            except (wave.Error, EOFError) as error:
                raise ValueError(f"The WAV file could not be read: {error}") from error
            stream.seek(0)
            if frames * FRAME_BYTES != data_size(stream, size):
                raise ValueError("The WAV audio length is inconsistent")
        return frames

    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        self.check_identity()
        if any(r.start < 0 or r.end > self.frames for r in ranges):
            raise ValueError("Requested range exceeds the audio file")
        for region in ranges:
            cancel.check()
            if not region.frames:
                continue
            if self.path.suffix.lower() == ".flac":
                self._flac(region, cancel, consume)
            elif self.path.suffix.lower() == ".mp3":
                from .mp3 import stream_mp3

                stream_mp3(self.path, region, cancel, consume)
            elif self.path.suffix.lower() == ".m4a":
                from .alac import stream_alac

                stream_alac(self.path, region, cancel, consume)
            elif self.path.suffix.lower() == ".opus":
                from .opus import stream_opus

                stream_opus(self.path, self.frames, region, cancel, consume)
            else:
                with wave.open(str(self.path), "rb") as audio:
                    audio.setpos(region.start)
                    remaining = region.frames
                    while remaining:
                        cancel.check()
                        block = audio.readframes(min(remaining, 8192))
                        if not block or len(block) % 4:
                            raise ValueError("The audio file is truncated")
                        consume(block)
                        remaining -= len(block) // 4

        self.check_identity()

    def check_identity(self) -> None:
        stat = self.path.stat()
        if (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns) != self.identity:
            raise ValueError(
                f"The audio file changed since it was selected: {self.path.name}"
            )

    def _flac(
        self,
        region: SampleRange,
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        from openaudiocopy_flac import executable

        pending = bytearray()
        received = 0

        def decoded(block: bytes) -> None:
            nonlocal received
            pending.extend(block)
            count = len(pending) // 4 * 4
            received += count // 4
            if received > region.frames:
                raise ValueError("Decoded audio exceeds the requested range")
            consume(bytes(pending[:count]))
            del pending[:count]

        selection = (
            ()
            if region.start == 0 and region.end == self.frames
            else (f"--skip={region.start}", f"--until={region.end}")
        )
        run_process(
            (
                str(executable()),
                "--decode",
                "--silent",
                "--stdout",
                "--force-raw-format",
                "--endian=little",
                "--sign=signed",
                *selection,
                "--",
                str(self.path),
            ),
            cancel,
            stdout_sink=decoded,
        )
        if pending or received != region.frames:
            raise ValueError("Decoded audio is shorter than the requested range")


@dataclass(frozen=True, slots=True)
class DeferredFileSource:
    """Inspect a selected output on the playback worker, with its cancellation token."""

    path: Path

    def prepare(self, cancel: CancellationToken) -> FileSource:
        return FileSource.inspect(self.path, cancel)

    def stream(
        self,
        ranges: tuple[SampleRange, ...],
        cancel: CancellationToken,
        consume: Callable[[bytes], None],
    ) -> None:
        cancel.check()
        source = FileSource.inspect(self.path, cancel)
        source.stream(ranges, cancel, consume)
