"""Ogg Opus timing and deterministic CD-rate decoding through opusdec."""

import hashlib
import struct
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.encoding.process import run_process

from .ogg import PacketReader, pages
from .pcm_stream import PcmSlice


@dataclass(frozen=True, slots=True)
class OpusInfo:
    frames: int
    samples_48k: int
    delay: int
    padding: int
    input_rate: int
    output_gain: int
    audio_sha256: str
    comments: bytes


def _duration(packet: bytes) -> int:
    if not packet or len(packet) > 61440:
        raise ValueError("Invalid Opus audio packet size")
    toc = packet[0]
    if toc & 128:
        samples = 120 << ((toc >> 3) & 3)
    elif toc & 96 == 96:
        samples = 960 if toc & 8 else 480
    else:
        size = (toc >> 3) & 3
        samples = 2880 if size == 3 else 480 << size

    code = toc & 3
    if code == 3:
        if len(packet) < 2:
            raise ValueError("Truncated Opus audio packet")
        count = packet[1] & 63
    else:
        count = 1 if code == 0 else 2
    if not count or count * samples > 5760:
        raise ValueError("Invalid Opus packet duration")
    return count * samples


def inspect_opus(path: Path, cancel: CancellationToken | None = None) -> OpusInfo:
    token = cancel or CancellationToken()
    reader = PacketReader()
    serial = None
    packet_count = total = last_position = 0
    delay = input_rate = output_gain = 0
    comments = b""
    finished = False
    digest = hashlib.sha256()

    for sequence, page in enumerate(pages(path, token)):
        if finished:
            raise ValueError("Chained Opus streams are not supported")
        if sequence == 0:
            serial = page.serial
            if page.flags != 2 or page.position != 0:
                raise ValueError("Opus stream has no valid beginning")
        elif page.flags & 2:
            raise ValueError("Unexpected beginning of an Opus stream")
        if page.sequence != sequence or page.serial != serial:
            raise ValueError("Ogg pages are missing or contain multiple streams")

        packets = reader.read(page)
        if sequence == 0 and (len(packets) != 1 or reader.pending):
            raise ValueError("Opus identification header must occupy its own page")
        audio_on_page = False
        last_duration = 0
        for packet in packets:
            if packet_count == 0:
                if (
                    len(packet) != 19
                    or packet[:8] != b"OpusHead"
                    or packet[8] > 15
                    or packet[9] != 2
                    or packet[18] != 0
                ):
                    raise ValueError("Choose a supported stereo Opus file")
                delay, input_rate, output_gain = struct.unpack_from("<HIh", packet, 10)
                digest.update(packet)
            elif packet_count == 1:
                if not packet.startswith(b"OpusTags"):
                    raise ValueError("Opus comment header is missing")
                comments = packet[8:]
            else:
                last_duration = _duration(packet)
                total += last_duration
                audio_on_page = True
                digest.update(len(packet).to_bytes(4, "little"))
                digest.update(packet)
            packet_count += 1

        if audio_on_page:
            if page.position < last_position or page.position > total:
                raise ValueError("Opus page timing is inconsistent")
            if not page.flags & 4 and page.position != total:
                raise ValueError("Opus file has unsupported initial sample timing")
            last_position = page.position
        if page.flags & 4:
            if (
                reader.pending
                or not audio_on_page
                or page.position < delay
                or page.position < total - last_duration
            ):
                raise ValueError("Opus stream has an incomplete ending")
            finished = True

    if not finished or packet_count < 3:
        raise ValueError("Opus audio is truncated or empty")
    samples = last_position - delay
    return OpusInfo(
        frames=samples * 44100 // 48000,
        samples_48k=samples,
        delay=delay,
        padding=total - last_position,
        input_rate=input_rate,
        output_gain=output_gain,
        audio_sha256=digest.hexdigest(),
        comments=comments,
    )


def stream_opus(
    path: Path,
    frames: int,
    region: SampleRange,
    cancel: CancellationToken,
    consume: Callable[[bytes], None],
) -> None:
    from openaudiocopy_opus import decoder

    output = PcmSlice(frames, region, consume)
    # Decode before selecting the range. Both Opus preroll and resampler
    # history must match a complete decode, including very short selections.
    run_process(
        (
            str(decoder()),
            "--quiet",
            "--no-dither",
            "--gain",
            "0",
            "--rate",
            "44100",
            str(path),
            "-",
        ),
        cancel,
        stdout_sink=output.write,
    )
    output.finish()
