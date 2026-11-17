"""Inspect RIFF chunk extents without decoding or scanning the PCM payload."""

import struct
from typing import BinaryIO

from openaudiocopy.core.models.units import FRAME_BYTES


def data_size(
    stream: BinaryIO, file_size: int, *, frame_bytes: int = FRAME_BYTES
) -> int:
    """Return the complete declared PCM payload size within its container."""
    if frame_bytes < 1:
        raise ValueError("PCM frames must contain at least one byte")
    header = stream.read(12)
    if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
        raise ValueError("The audio file is not a RIFF WAVE file")

    riff_end = 8 + struct.unpack_from("<I", header, 4)[0]
    if riff_end < 12 or riff_end > file_size:
        raise ValueError("The WAV RIFF container is truncated")

    position = 12
    while position < riff_end:
        if riff_end - position < 8:
            raise ValueError("The WAV chunk header is truncated")
        stream.seek(position)
        header = stream.read(8)
        if len(header) != 8:
            raise ValueError("The WAV chunk header is truncated")
        name, size = struct.unpack("<4sI", header)
        end = position + 8 + size
        if end > riff_end or end > file_size:
            raise ValueError("The WAV chunk data is truncated")
        if name == b"data":
            if size % frame_bytes:
                raise ValueError("WAV audio data contains an incomplete stereo frame")
            return size

        # RIFF pads odd chunks to an even address; that byte is not payload.
        position = end + size % 2
        if position > riff_end:
            raise ValueError("The WAV chunk padding is truncated")

    raise ValueError("The WAV file has no audio data chunk")
