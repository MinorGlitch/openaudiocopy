"""Strict CD-format MPEG frame accounting and gapless decoding through mpg123."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.encoding.process import run_process

_BITRATES = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)


def _crc_table() -> tuple[int, ...]:
    values = []
    for value in range(256):
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
        values.append(value)
    return tuple(values)


_CRC = _crc_table()


def crc16(data: bytes, value: int = 0) -> int:
    for byte in data:
        value = (value >> 8) ^ _CRC[(value ^ byte) & 255]
    return value


@dataclass(frozen=True, slots=True)
class Mp3Info:
    frames: int
    mpeg_frames: int
    delay: int
    padding: int
    gapless: bool
    bitrates: tuple[int, ...]
    mode: int | None
    target_bitrate: int | None
    id3_size: int
    music_crc: int | None
    quality: int | None


def id3_size(header: bytes) -> int:
    if not header.startswith(b"ID3"):
        return 0
    if (
        len(header) != 10
        or header[3] not in (2, 3, 4)
        or any(b & 128 for b in header[6:])
    ):
        raise ValueError("Invalid ID3 header")
    size = 0
    for byte in header[6:]:
        size = (size << 7) | byte
    if size > 32 * 1024 * 1024:
        raise ValueError("MP3 metadata exceeds the size limit")
    return 10 + size + (10 if header[3] == 4 and header[5] & 16 else 0)


def inspect_mp3(path: Path, cancel: CancellationToken | None = None) -> Mp3Info:
    """Count every frame; never infer complete audio from a duration estimate."""
    token = cancel or CancellationToken()
    end = path.stat().st_size
    with path.open("rb") as stream:
        tag_size = id3_size(stream.read(10))
        if end >= 128:
            stream.seek(end - 128)
            if stream.read(3) == b"TAG":
                end -= 128
        position = tag_size
        count = 0
        rates = set()
        first = b""
        music_crc = 0
        while position < end:
            token.check()
            stream.seek(position)
            raw = stream.read(4)
            if len(raw) != 4:
                raise ValueError("Truncated MPEG header")
            header = int.from_bytes(raw, "big")
            index = (header >> 12) & 15
            if (
                header >> 21 != 0x7FF
                or (header >> 19) & 3 != 3
                or (header >> 17) & 3 != 1
                or (header >> 10) & 3 != 0
                or not 0 < index < 15
            ):
                raise ValueError(
                    "MP3 must contain contiguous MPEG-1 Layer III at 44.1 kHz"
                )
            bitrate = _BITRATES[index]
            length = 144000 * bitrate // 44100 + ((header >> 9) & 1)
            if position + length > end:
                raise ValueError("Truncated MPEG audio frame")
            frame = raw + stream.read(length - 4)
            if len(frame) != length:
                raise ValueError("Truncated MPEG audio")
            if count == 0:
                first = frame
            else:
                music_crc = crc16(frame, music_crc)
                rates.add(bitrate)
            count += 1
            position += length
    if not count:
        raise ValueError("MP3 contains no audio frames")

    delay = padding = 0
    mode = target = expected_crc = quality = None
    gapless = False
    audio_count = count
    # The Xing header follows the side information: 17 bytes for a mono
    # frame, 32 otherwise. Mono decodes as two equal channels.
    xing = 4 + (17 if (int.from_bytes(first[:4], "big") >> 6) & 3 == 3 else 32)
    if first[xing : xing + 4] in (b"Xing", b"Info"):
        audio_count -= 1
        flags = int.from_bytes(first[xing + 4 : xing + 8], "big")
        if flags & ~15:
            raise ValueError("Unknown Xing header flags")
        offset = xing + 8
        if flags & 1:
            declared = int.from_bytes(first[offset : offset + 4], "big")
            if declared != audio_count:
                raise ValueError("MP3 frame count differs from its Xing header")
            offset += 4
        if flags & 2:
            declared = int.from_bytes(first[offset : offset + 4], "big")
            if declared != end - tag_size:
                raise ValueError("MP3 byte count differs from its Xing header")
            offset += 4
        if flags & 4:
            offset += 100
        if flags & 8:
            quality = int.from_bytes(first[offset : offset + 4], "big")
            offset += 4
        if len(first) < offset:
            raise ValueError("Truncated Xing header")
        if first[offset : offset + 4] in (b"LAME", b"Lavf", b"Lavc"):
            if len(first) < offset + 36:
                raise ValueError("Truncated encoder delay/padding tag")
            packed = int.from_bytes(first[offset + 21 : offset + 24], "big")
            delay, padding = packed >> 12, packed & 4095
            gapless = True
            if first[offset : offset + 4] == b"LAME":
                if crc16(first[: offset + 34]) != int.from_bytes(
                    first[offset + 34 : offset + 36], "big"
                ):
                    raise ValueError("LAME header checksum mismatch")
                expected_crc = int.from_bytes(first[offset + 32 : offset + 34], "big")
                if music_crc != expected_crc:
                    raise ValueError("MP3 audio checksum mismatch")
                mode = first[offset + 9] & 15
                target = first[offset + 20]
    if not gapless:
        raise ValueError(
            "MP3 needs a supported encoder delay/padding tag for addressed audio"
        )
    frames = audio_count * 1152 - delay - padding
    if frames < 0:
        raise ValueError("MP3 delay and padding exceed the audio length")
    return Mp3Info(
        frames,
        audio_count,
        delay,
        padding,
        gapless,
        tuple(sorted(rates)),
        mode,
        target,
        tag_size,
        expected_crc,
        quality,
    )


def stream_mp3(
    path: Path,
    region: SampleRange,
    cancel: CancellationToken,
    consume: Callable[[bytes], None],
) -> None:
    from openaudiocopy_mp3 import decoder

    pending = bytearray()
    count = 0

    def decoded(block: bytes) -> None:
        nonlocal count
        pending.extend(block)
        size = len(pending) // 4 * 4
        count += size // 4
        if count > region.frames:
            raise ValueError("MP3 decoder exceeded the requested sample count")
        if size:
            consume(bytes(pending[:size]))
            del pending[:size]

    run_process(
        (str(decoder()), str(path), str(region.start), str(region.frames)),
        cancel,
        stdout_sink=decoded,
    )
    if pending or count != region.frames:
        raise ValueError("MP3 decoder returned an incomplete sample range")
