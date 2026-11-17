"""Publish a checked WAV without overwriting an existing file."""

import hashlib
import os
import struct
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO

from openaudiocopy.audiofiles.native_pcm import NativePcmFile
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.pcm import PcmFormat

MAX_DATA_BYTES = 0xFFFFFFFF - 36


def _header(format: PcmFormat, size: int) -> bytes:
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        size + 36,
        b"WAVE",
        b"fmt ",
        16,
        1,
        format.channels,
        format.sample_rate,
        format.sample_rate * format.frame_bytes,
        format.frame_bytes,
        format.bits_per_sample,
        b"data",
        size,
    )


def _write_all(stream: BinaryIO, data: bytes) -> None:
    remaining = memoryview(data)
    while remaining:
        count = stream.write(remaining)
        if count is None or count <= 0:
            raise OSError("Recording write did not complete")
        remaining = remaining[count:]


class RecordingFile:
    def __init__(self, destination: Path, format: PcmFormat) -> None:
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("Choose a new filename; this file already exists")
        self.destination, self.format = destination, format
        descriptor, name = tempfile.mkstemp(
            dir=destination.parent, prefix=".oac-recording-", suffix=".wav"
        )
        self.temporary = Path(name)
        self.stream = os.fdopen(descriptor, "w+b", buffering=0)
        self.size = 0
        self.digest = hashlib.sha256()
        try:
            _write_all(self.stream, _header(format, 0))
        except BaseException:
            self.discard()
            raise

    def append(self, block: bytes) -> None:
        if len(block) % self.format.frame_bytes:
            raise ValueError("Recording data contains an incomplete PCM frame")
        if self.size + len(block) > MAX_DATA_BYTES:
            raise ValueError("The WAV size limit has been reached")
        try:
            _write_all(self.stream, block)
        except BaseException:
            self.stream.truncate(44 + self.size)
            self.stream.seek(44 + self.size)
            raise
        self.size += len(block)
        self.digest.update(block)

    def finish(self) -> Path:
        self.stream.seek(0)
        _write_all(self.stream, _header(self.format, self.size))
        self.stream.flush()
        os.fsync(self.stream.fileno())
        self.stream.close()
        audio = NativePcmFile.inspect(self.temporary)
        digest = hashlib.sha256()
        audio.stream(CancellationToken(), digest.update)
        if audio.frames * self.format.frame_bytes != self.size or (
            digest.digest() != self.digest.digest()
        ):
            raise ValueError("The saved recording failed PCM validation")
        os.link(self.temporary, self.destination)
        # Publication is complete even if removal of the temporary name fails.
        with suppress(OSError):
            self.temporary.unlink()
        return self.destination

    def discard(self) -> None:
        self.stream.close()
        self.temporary.unlink(missing_ok=True)
