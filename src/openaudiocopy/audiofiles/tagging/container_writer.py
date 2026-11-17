"""Stage a container edit and verify its unchanged compressed audio packets."""

import hashlib
import os
from pathlib import Path

from openaudiocopy.audiofiles.mp4_structure import audio_hash, inspect_alac
from openaudiocopy.audiofiles.opus import inspect_opus
from openaudiocopy.core.control import CancellationToken

from . import mp4, opus
from .model import ContainerUpdate


def compressed_hash(path: Path, cancel: CancellationToken) -> str:
    if path.suffix.lower() == ".m4a":
        return audio_hash(path, inspect_alac(path, cancel), cancel)
    return inspect_opus(path, cancel).audio_sha256


def write_container(
    path: Path,
    expected_sha256: str,
    prepared: ContainerUpdate,
    destination: Path,
    cancel: CancellationToken,
) -> None:
    original_audio = compressed_hash(path, cancel)
    digest = hashlib.sha256()
    with path.open("rb") as stream, destination.open("xb") as output:
        while block := stream.read(262144):
            cancel.check()
            digest.update(block)
            output.write(block)
        output.flush()
        os.fsync(output.fileno())
    if digest.hexdigest() != expected_sha256:
        raise ValueError(f"File changed since review: {path.name}")

    cancel.check()
    adapter = mp4 if path.suffix.lower() == ".m4a" else opus
    adapter.update(destination, prepared.edit)
    cancel.check()
    if compressed_hash(destination, cancel) != original_audio:
        raise ValueError(f"Tag update changed the compressed audio: {path.name}")
    with destination.open("r+b") as output:
        os.fsync(output.fileno())
