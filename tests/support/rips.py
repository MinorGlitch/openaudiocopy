"""FLAC files of known audio for saved-rip tests."""

import wave
from pathlib import Path

from mutagen.flac import Picture

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.audiofiles.tagging import flac
from openaudiocopy.audiofiles.vorbis import VorbisComments, write_comments
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.external.http import Request, Response
from openaudiocopy.external.resources import ResourceClient
from support.ctdb_repair import RECOVERY, response
from support.http import ScriptedTransport


def flac_file(path: Path, pcm: bytes) -> None:
    token = CancellationToken()
    raw = path.with_suffix(".pcm")
    raw.write_bytes(pcm)
    checksums = PcmChecksums()
    checksums.update(pcm)
    preset = OutputPreset()
    encode_flac(
        raw,
        path,
        checksums.digest(),
        EncoderMetadata(),
        preset,
        resolve_encoder(preset, token),
        token,
        lambda *_: None,
    )

    previous = flac.inspect(path)
    audio = path.read_bytes()[previous.audio_start :]
    comment = VorbisComments(
        b"Independent saved-rip reviewer",
        (
            ("Artist", "One"),
            ("ARTIST", "Two"),
            ("CUSTOM~FIELD", "Retain"),
            ("replaygain_album_gain", "-3 dB"),
            ("R128_TRACK_GAIN", "256"),
        ),
    )
    linked = Picture()
    linked.mime = "-->"
    linked.type = 4
    linked.desc = "Linked back cover"
    linked.data = b"art/Back%20cover.png"
    blocks = [
        (kind, write_comments(comment) if kind == 4 else data)
        for kind, data in flac.blocks(previous.prefix)
    ]
    blocks.extend(((2, b"OACTopaque application data"), (6, linked.write())))
    prefix = b"fLaC" + b"".join(
        bytes((kind | (128 if index == len(blocks) - 1 else 0),))
        + len(data).to_bytes(3, "big")
        + data
        for index, (kind, data) in enumerate(blocks)
    )
    path.write_bytes(prefix + audio)


def answer_rip_services(request: Request, cancel: CancellationToken) -> Response:
    """Answer CTDB lookup and recovery; AccurateRip has no record of the disc."""
    if "lookup2.php" in request.url:
        return Response(200, response())
    if "p.cuetools.net/42" in request.url:
        return Response(200, RECOVERY)
    if "accuraterip" in request.url:
        return Response(404, b"")
    raise AssertionError(request.url)


def client(path: Path) -> ResourceClient:
    return ScriptedTransport(answer_rip_services).client(path)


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
