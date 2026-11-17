import wave
from pathlib import Path

from fixtures.ctdb.repair.helpers import RECOVERY, response

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.http import Request, Response
from openaudiocopy.external.resources import ResourceClient


class Transport:
    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        if "lookup2.php" in request.url:
            return Response(200, response())
        if "p.cuetools.net/42" in request.url:
            return Response(200, RECOVERY)
        if "accuraterip" in request.url:
            return Response(404, b"")
        raise AssertionError(request.url)


def client(path: Path) -> ResourceClient:
    return ResourceClient(Transport(), ResponseCache(path / "responses.sqlite3"))


def wave_file(path: Path, pcm: bytes) -> Path:
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    return path


def read(path: Path) -> bytes:
    source = FileSource.inspect(path)
    output = bytearray()
    source.stream(
        (SampleRange(SampleFramePosition(0), SampleFramePosition(source.frames)),),
        CancellationToken(),
        output.extend,
    )
    return bytes(output)


def image(path: Path, pcm: bytes) -> Path:
    wave_file(path / "image.wav", pcm)
    cue = path / "album.cue"
    cue.write_text(
        'FILE "image.wav" WAVE\n TRACK 01 AUDIO\n  INDEX 01 00:00:00\n'
        " TRACK 02 AUDIO\n  INDEX 01 00:00:20\n"
    )
    return cue
