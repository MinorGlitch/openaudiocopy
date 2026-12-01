import struct
from pathlib import Path

import pytest
from mutagen.ogg import OggPage
from support.codecs import decode, pcm

from openaudiocopy.audiofiles.mp4_structure import inspect_alac
from openaudiocopy.audiofiles.opus import inspect_opus
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

FIXTURES = Path(__file__).parents[1] / "fixtures" / "codecs"


@pytest.mark.parametrize("name", ["apple", "ffmpeg"])
def test_independent_alac_files_decode_exactly(name: str) -> None:
    path = FIXTURES / (name + ".m4a")
    assert inspect_alac(path).frames == 44147
    assert decode(path) == pcm()


def test_independent_opus_file_has_expected_playable_length() -> None:
    path = FIXTURES / "ffmpeg.opus"
    info = inspect_opus(path)
    assert info.samples_48k == 48000 and info.frames == 44100
    decoded = decode(path)
    assert len(decoded) == 44100 * 4
    original = struct.unpack("<88200h", pcm(44100))
    actual = struct.unpack("<88200h", decoded)
    error = sum((a - b) ** 2 for a, b in zip(original, actual, strict=True))
    energy = sum(a * a for a in original)
    assert error / energy < 0.01


@pytest.mark.parametrize("extension", ["m4a", "opus"])
def test_truncated_container_is_rejected(tmp_path: Path, extension: str) -> None:
    data = (FIXTURES / ("ffmpeg." + extension)).read_bytes()
    path = tmp_path / ("truncated." + extension)
    for lost in (1, 3, 100):
        path.write_bytes(data[:-lost])
        with pytest.raises(ValueError):
            FileSource.inspect(path)


def test_opus_crc_and_end_trim_are_checked(tmp_path: Path) -> None:
    path = tmp_path / "bad.opus"
    data = bytearray((FIXTURES / "ffmpeg.opus").read_bytes())
    data[-5] ^= 64
    path.write_bytes(data)
    with pytest.raises(ValueError, match="checksum"):
        inspect_opus(path)
    with (FIXTURES / "ffmpeg.opus").open("rb") as stream:
        pages = []
        while stream.tell() < (FIXTURES / "ffmpeg.opus").stat().st_size:
            pages.append(OggPage(stream))
    pages[-1].position = 312
    path.write_bytes(b"".join(p.write() for p in pages))
    with pytest.raises(ValueError, match="ending|timing"):
        inspect_opus(path)


@pytest.mark.parametrize("extension", ["m4a", "opus"])
def test_decoding_cancels_from_consumer(extension: str) -> None:
    source = FileSource.inspect(FIXTURES / ("ffmpeg." + extension))
    token = CancellationToken()

    def consume(block: bytes) -> None:
        token.cancel()

    with pytest.raises(JobCancelled):
        source.stream(
            (SampleRange(SampleFramePosition(0), SampleFramePosition(source.frames)),),
            token,
            consume,
        )
