"""Small deterministic audio fixtures independent of the encoder implementation."""

import base64
import struct
import subprocess
from pathlib import Path

from openaudiocopy_flac import executable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import resolve_encoder
from openaudiocopy.encoding.model import EncodingRequest, PcmArtifact

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AA"
    "AAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


def pcm(frames: int = 5000) -> bytes:
    return b"".join(
        struct.pack("<hh", (i * 731) % 65536 - 32768, (i * 997) % 65536 - 32768)
        for i in range(frames)
    )


def artifact(directory: Path) -> PcmArtifact:
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / "source.pcm"
    audio = pcm()
    source.write_bytes(audio)
    checksums = PcmChecksums()
    checksums.update(audio)
    return PcmArtifact(source, checksums.digest())


def request(
    source: PcmArtifact, output: Path, preset: OutputPreset | None = None
) -> EncodingRequest:
    selected = preset or OutputPreset()
    return EncodingRequest(
        artifact=source,
        destination=output,
        preset=selected,
        identity=resolve_encoder(selected, CancellationToken()),
        tags=AudioTags(),
        track_numbers=(1,),
    )


def decode(path: Path) -> bytes:
    return subprocess.check_output(
        [
            str(executable()),
            "--decode",
            "--silent",
            "--stdout",
            "--force-raw-format",
            "--endian=little",
            "--sign=signed",
            "--",
            str(path),
        ]
    )
