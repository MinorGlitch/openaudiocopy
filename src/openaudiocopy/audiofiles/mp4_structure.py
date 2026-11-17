"""Validate ALAC packet extents and exact sample timing in an M4A container."""

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from mutagen.mp4 import Atom, Atoms, MP4Info

from openaudiocopy.core.control import CancellationToken

MAX_MOOV_BYTES = 32 * 1024 * 1024
_CONTAINERS = {
    b"moov",
    b"udta",
    b"trak",
    b"mdia",
    b"meta",
    b"ilst",
    b"stbl",
    b"minf",
    b"moof",
    b"traf",
}


@dataclass(frozen=True, slots=True)
class AlacInfo:
    frames: int
    chunks: tuple[tuple[int, int], ...]


def _child(atom: Atom, name: bytes) -> Atom:
    found = [a for a in atom.children or () if a.name == name]
    if len(found) != 1:
        raise ValueError("M4A sample table is missing or duplicated")
    return found[0]


def _data(stream: BinaryIO, atom: Atom) -> bytes:
    if atom.length > MAX_MOOV_BYTES:
        raise ValueError("M4A metadata exceeds 32 MiB")
    ok, data = atom.read(stream)
    if not ok:
        raise ValueError("Truncated M4A metadata")
    return data


def _table(stream: BinaryIO, atom: Atom, width: int) -> bytes:
    data = _data(stream, atom)
    if len(data) < 8 or data[:4] != bytes(4):
        raise ValueError("Invalid M4A sample table")
    count = int.from_bytes(data[4:8], "big")
    if len(data) != 8 + count * width:
        raise ValueError("M4A sample table length is inconsistent")
    return data[8:]


def inspect_alac(path: Path, cancel: CancellationToken | None = None) -> AlacInfo:
    token = cancel or CancellationToken()
    size = path.stat().st_size
    try:
        with path.open("rb") as stream:
            _check_bounds(stream, size, token)
            stream.seek(0)
            atoms = Atoms(stream)
            position = 0
            for atom in atoms.atoms:
                token.check()
                if atom.offset != position or atom.length < 8:
                    raise ValueError("Invalid M4A container layout")
                position += atom.length
            if position != size or sum(a.name == b"moov" for a in atoms.atoms) != 1:
                raise ValueError("M4A container is truncated or has duplicate metadata")
            moov = atoms[b"moov"]
            if moov.length > MAX_MOOV_BYTES:
                raise ValueError("M4A metadata exceeds 32 MiB")
            if any(a.name == b"moof" for a in atoms.atoms):
                raise ValueError("Fragmented M4A files are not supported")
            tracks = [a for a in moov.children or () if a.name == b"trak"]
            if len(tracks) != 1:
                raise ValueError("Choose an M4A file with one ALAC audio track")
            info = MP4Info(atoms, stream)
            if (
                info.codec,
                info.channels,
                info.bits_per_sample,
                info.sample_rate,
            ) != ("alac", 2, 16, 44100):
                raise ValueError("M4A input must contain stereo 44.1 kHz, 16-bit ALAC")
            mdhd = _data(stream, atoms[b"moov.trak.mdia.mdhd"])
            if mdhd[0] == 0 and len(mdhd) >= 24:
                rate, frames = struct.unpack_from(">II", mdhd, 12)
            elif mdhd[0] == 1 and len(mdhd) >= 36:
                rate, frames = struct.unpack_from(">IQ", mdhd, 20)
            else:
                raise ValueError("Unsupported M4A media duration")
            if rate != 44100 or frames <= 0:
                raise ValueError("Invalid ALAC sample count")
            _check_edits(stream, tracks[0], atoms[b"moov.mvhd"], frames)
            table = atoms[b"moov.trak.mdia.minf.stbl"]
            timing = _table(stream, _child(table, b"stts"), 8)
            packet_count = sample_count = 0
            for count, duration in struct.iter_unpack(">II", timing):
                if not count or not duration:
                    raise ValueError("Invalid ALAC packet duration")
                packet_count += count
                sample_count += count * duration
            if sample_count != frames:
                raise ValueError("ALAC packet timing differs from its duration")
            chunks = _chunks(stream, table, packet_count, atoms, token)
    except (KeyError, IndexError, struct.error) as error:
        raise ValueError("Incomplete ALAC container metadata") from error

    return AlacInfo(frames, chunks)


def _check_bounds(stream: BinaryIO, size: int, cancel: CancellationToken) -> None:
    """Bound atom nesting and extents before a container library walks the tree."""
    pending = [(0, size, 0)]
    count = 0
    while pending:
        position, end, depth = pending.pop()
        if depth > 16:
            raise ValueError("M4A metadata is nested too deeply")
        while position < end:
            cancel.check()
            stream.seek(position)
            header = stream.read(8)
            if len(header) != 8:
                raise ValueError("Truncated M4A atom")
            length, name = struct.unpack(">I4s", header)
            header_size = 8
            if length == 1:
                length = struct.unpack(">Q", stream.read(8))[0]
                header_size = 16
            elif length == 0 and depth == 0:
                length = end - position
            if length < header_size or position + length > end:
                raise ValueError("M4A atom exceeds its containing region")
            if name == b"moov" and length > MAX_MOOV_BYTES:
                raise ValueError("M4A metadata exceeds 32 MiB")
            count += 1
            if count > 100000:
                raise ValueError("M4A has too many metadata atoms")
            if name in _CONTAINERS:
                start = position + header_size + (4 if name == b"meta" else 0)
                if start > position + length:
                    raise ValueError("Truncated M4A container atom")
                pending.append((start, position + length, depth + 1))
            position += length


def _check_edits(stream: BinaryIO, track: Atom, movie: Atom, frames: int) -> None:
    edits = [a for a in track.children or () if a.name == b"edts"]
    if not edits:
        return
    if len(edits) != 1:
        raise ValueError("Duplicate M4A edit list")
    data = _data(stream, edits[0])
    if len(data) not in (28, 36) or data[4:8] != b"elst":
        raise ValueError("Unsupported M4A edit list")
    if int.from_bytes(data[:4], "big") != len(data) or data[9:12] != bytes(3):
        raise ValueError("Invalid M4A edit list")
    if int.from_bytes(data[12:16], "big") != 1:
        raise ValueError("M4A files with an edited audio timeline are unsupported")
    if data[8] == 0 and len(data) == 28:
        duration, start, rate = struct.unpack_from(">IiI", data, 16)
    elif data[8] == 1 and len(data) == 36:
        duration, start, rate = struct.unpack_from(">QqI", data, 16)
    else:
        raise ValueError("Unsupported M4A edit-list version")
    header = _data(stream, movie)
    offset = 20 if header[0] == 1 else 12
    timescale = struct.unpack_from(">I", header, offset)[0]
    # A single full-length entry at rate 1 does not alter the audio timeline.
    # FFmpeg writes this entry even for an untrimmed, delay-free ALAC stream.
    expected = (frames * timescale + 44099) // 44100
    if not timescale or start != 0 or rate != 65536 or duration != expected:
        raise ValueError("M4A files with an edited audio timeline are unsupported")


def _chunks(
    stream: BinaryIO,
    table: Atom,
    packet_count: int,
    atoms: Atoms,
    cancel: CancellationToken,
) -> tuple[tuple[int, int], ...]:
    sizes = _data(stream, _child(table, b"stsz"))
    if len(sizes) < 12 or sizes[:4] != bytes(4):
        raise ValueError("Invalid ALAC packet-size table")
    fixed, count = struct.unpack_from(">II", sizes, 4)
    if count != packet_count or len(sizes) != 12 + (0 if fixed else count * 4):
        raise ValueError("ALAC packet counts disagree")

    names = tuple(a.name for a in table.children or ())
    large = b"co64" in names
    if large and b"stco" in names:
        raise ValueError("Duplicate M4A chunk offsets")
    offsets = _table(
        stream, _child(table, b"co64" if large else b"stco"), 8 if large else 4
    )
    mapping = tuple(
        struct.iter_unpack(">III", _table(stream, _child(table, b"stsc"), 12))
    )
    if not mapping or mapping[0][0] != 1:
        raise ValueError("ALAC chunk mapping is missing")
    if any(
        not samples or description != 1 or (i and first <= mapping[i - 1][0])
        for i, (first, samples, description) in enumerate(mapping)
    ):
        raise ValueError("Invalid ALAC chunk mapping")
    media = tuple(
        (a._dataoffset, a.offset + a.length) for a in atoms.atoms if a.name == b"mdat"
    )
    result = []
    packet = mapping_index = 0
    last_end = 0
    for index, (offset,) in enumerate(
        struct.iter_unpack(">Q" if large else ">I", offsets), 1
    ):
        cancel.check()
        if mapping_index + 1 < len(mapping) and mapping[mapping_index + 1][0] == index:
            mapping_index += 1
        count = mapping[mapping_index][1]
        if packet + count > packet_count:
            raise ValueError("ALAC chunks exceed the packet count")
        size = fixed * count
        if not fixed:
            size = sum(
                struct.unpack_from(">I", sizes, 12 + n * 4)[0]
                for n in range(packet, packet + count)
            )
        packet += count
        end = offset + size
        if (
            not size
            or offset < last_end
            or not any(start <= offset and end <= stop for start, stop in media)
        ):
            raise ValueError("ALAC audio lies outside the media data")
        result.append((offset, size))
        last_end = end
    if packet != packet_count or mapping_index != len(mapping) - 1:
        raise ValueError("ALAC chunks do not cover every audio packet")
    return tuple(result)


def audio_hash(path: Path, info: AlacInfo, cancel: CancellationToken) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for offset, size in info.chunks:
            stream.seek(offset)
            while size:
                cancel.check()
                block = stream.read(min(size, 262144))
                if not block:
                    raise ValueError("ALAC audio is truncated")
                digest.update(block)
                size -= len(block)
    return digest.hexdigest()
