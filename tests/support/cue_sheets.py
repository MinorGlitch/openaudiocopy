"""Read written CUE sheets independently and check them against the virtual disc.

The reader shares no code with the application's parser or writer. The checks
compare each INDEX with the audio actually written at that position and with
the authored layout of the virtual disc, so a sheet cannot agree with itself
by construction.
"""

import shlex
import wave
from dataclasses import dataclass, field
from pathlib import Path

from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.devices.virtual import PcmSource

FRAMES_PER_SECTOR = 588
BYTES_PER_FRAME = 4
UTF8_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class SheetIndex:
    track: int
    number: int
    filename: str
    sectors: int


@dataclass
class WrittenSheet:
    lines: list[str]
    files: list[tuple[str, str]] = field(default_factory=list)
    indices: list[SheetIndex] = field(default_factory=list)
    pregaps: dict[int, int] = field(default_factory=dict)
    album_lines: list[str] = field(default_factory=list)
    track_lines: dict[int, list[str]] = field(default_factory=dict)


def _sectors(time: str) -> int:
    minutes, seconds, frames = (int(part) for part in time.split(":"))
    assert len(time) == 8 and seconds < 60 and frames < 75, time
    return (minutes * 60 + seconds) * 75 + frames


def read_sheet(data: bytes, codec: str = "utf-8") -> WrittenSheet:
    """Every line must end in CRLF; a UTF-8 BOM is the caller's to check."""
    assert data.endswith(b"\r\n")
    assert data.count(b"\n") == data.count(b"\r\n")
    text = data.removeprefix(UTF8_BOM).decode(codec)
    sheet = WrittenSheet(lines=text.split("\r\n")[:-1])

    filename = ""
    track = 0
    for line in sheet.lines:
        parts = shlex.split(line)
        command = parts[0]
        if command == "FILE":
            assert len(parts) == 3, line
            filename = parts[1]
            sheet.files.append((parts[1], parts[2]))
        elif command == "TRACK":
            track = int(parts[1])
            sheet.track_lines[track] = []
            continue
        elif command == "INDEX":
            index = SheetIndex(track, int(parts[1]), filename, _sectors(parts[2]))
            sheet.indices.append(index)
        elif command == "PREGAP":
            sheet.pregaps[track] = _sectors(parts[1])

        if track:
            sheet.track_lines[track].append(line.strip())
        else:
            sheet.album_lines.append(line)
    return sheet


def wave_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as stream:
        params = (stream.getnchannels(), stream.getsampwidth(), stream.getframerate())
        assert params == (2, 2, 44100)
        return stream.readframes(stream.getnframes())


def authored_indices(layout: DiscLayout, number: int) -> dict[int, int]:
    """Each index of a track on the authored disc, INDEX 01 included."""
    track = next(item for item in layout.tracks if item.number == number)
    positions = {index.number: int(index.position) for index in track.indices}
    positions.setdefault(1, int(track.start))
    return positions


def index_failures(cue: Path, layout: DiscLayout, source: PcmSource) -> list[str]:
    """Where an INDEX does not name the authored audio in the written file.

    The two sectors around each index are compared, so that an index on a
    boundary between silence and audio is checked on both sides. At a file's
    beginning the second sector is compared instead, so that silence filled in
    for missing samples does not hide a shifted index.
    """
    sheet = read_sheet(cue.read_bytes())
    pcm = {name: wave_pcm(cue.parent / name) for name, _ in sheet.files}
    sector_bytes = FRAMES_PER_SECTOR * BYTES_PER_FRAME
    failures = []
    for index in sheet.indices:
        authored = authored_indices(layout, index.track).get(index.number)
        if authored is None:
            failures.append(f"TRACK {index.track:02d} INDEX {index.number:02d}")
            continue

        first, count = (index.sectors - 1, 2) if index.sectors else (1, 1)
        data = pcm[index.filename]
        window = data[first * sector_bytes : (first + count) * sector_bytes]
        expected = source.read(
            SampleFramePosition((authored + first - index.sectors) * FRAMES_PER_SECTOR),
            SampleFrameCount(count * FRAMES_PER_SECTOR),
        )
        if window != expected[: len(window)]:
            failures.append(
                f"TRACK {index.track:02d} INDEX {index.number:02d} at "
                f"{index.sectors} sectors of {index.filename} is not disc sector "
                f"{authored}"
            )
    return failures
