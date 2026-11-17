"""One bounded append-only PCM file shared by document snapshots and clipboard."""

from collections.abc import Callable, Iterable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioPiece, AudioSnapshot

DEFAULT_WORKING_BYTES = 8 * 1024**3


class PcmStorage:
    def __init__(
        self,
        directory: Path | None = None,
        maximum_bytes: int = DEFAULT_WORKING_BYTES,
    ) -> None:
        if maximum_bytes < 4 or maximum_bytes % 4:
            raise ValueError("Working storage limit must contain whole stereo frames")
        try:
            if directory is not None:
                directory = directory.expanduser().absolute()
                directory.mkdir(parents=True, exist_ok=True)
            self._directory = TemporaryDirectory(prefix="oac-editor-", dir=directory)
        except OSError as error:
            location = (
                str(directory) if directory is not None else "system temporary folder"
            )
            raise OSError(
                f"Cannot create the editor's working folder in {location}: "
                f"{error.strerror or error}"
            ) from error
        self.path = Path(self._directory.name) / "audio.pcm"
        self.path.touch()
        self.maximum_bytes = maximum_bytes
        self._frames = 0
        self._writer = Lock()

    @property
    def frames(self) -> int:
        return self._frames

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        if start < 0 or count < 0 or start + count > self._frames:
            raise ValueError("Working audio read is outside committed samples")
        if count > 262_144:
            raise ValueError("Working audio must be read in bounded blocks")
        with self.path.open("rb") as stream:
            stream.seek(start * 4)
            data = stream.read(count * 4)
        if len(data) != count * 4:
            raise ValueError("Working audio was truncated")
        cancel.check()
        return data

    def append(
        self, blocks: Iterable[bytes], frames: int, cancel: CancellationToken
    ) -> AudioSnapshot:
        def produce(consume: Callable[[bytes], None]) -> None:
            for block in blocks:
                consume(block)

        return self.append_stream(produce, frames, cancel)

    def append_stream(
        self,
        produce: Callable[[Callable[[bytes], None]], None],
        frames: int,
        cancel: CancellationToken,
    ) -> AudioSnapshot:
        if frames < 0:
            raise ValueError("Audio length cannot be negative")
        with self._writer:
            start = self._frames
            if (start + frames) * 4 > self.maximum_bytes:
                raise ValueError(
                    "The editor's working storage limit has been reached. "
                    "Save and reopen the audio to release edit history."
                )
            written = 0
            with self.path.open("r+b") as stream:
                stream.seek(start * 4)
                try:

                    def consume(block: bytes) -> None:
                        nonlocal written
                        cancel.check()
                        if len(block) % 4 or len(block) > 262_144 * 4:
                            raise ValueError("Edits must provide bounded whole frames")
                        written += len(block)
                        if written > frames * 4:
                            raise ValueError("Edit produced too many audio frames")
                        stream.write(block)

                    produce(consume)
                    cancel.check()
                    if written != frames * 4:
                        raise ValueError("Edit did not produce its complete audio")
                    stream.flush()
                except BaseException:
                    stream.truncate(start * 4)
                    raise
            # Readers may continue using the old prefix during an append. Only
            # a completed append makes its new interval available to snapshots.
            self._frames = start + frames
        if frames == 0:
            return AudioSnapshot(())
        return AudioSnapshot((AudioPiece(self, start, frames),))
