"""Write checked metadata while copying the compressed audio unchanged."""

import hashlib
import os
from collections import Counter
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.id3 import grouped_tags

from .adapter import inspect_tags
from .model import (
    MAX_METADATA_BYTES,
    ContainerTags,
    ContainerUpdate,
    FileTags,
    PrefixTags,
    PrefixUpdate,
    PreparedTags,
)


def write_tagged(
    path: Path,
    metadata: FileTags,
    expected_sha256: str,
    prepared: PreparedTags,
    destination: Path,
    cancel: CancellationToken,
) -> None:
    if isinstance(metadata, ContainerTags) and isinstance(prepared, ContainerUpdate):
        from .container_writer import write_container

        write_container(path, expected_sha256, prepared, destination, cancel)
        _check_tags(path, destination, prepared)
        os.chmod(destination, path.stat().st_mode & 0o777)
        return
    if not isinstance(metadata, PrefixTags) or not isinstance(prepared, PrefixUpdate):
        raise ValueError("Unsupported metadata container")
    digest = hashlib.sha256()
    audio_digest = hashlib.sha256()
    with path.open("rb") as stream, destination.open("xb") as output:
        original_prefix = stream.read(metadata.audio_start)
        digest.update(original_prefix)
        if original_prefix != metadata.prefix:
            raise ValueError(f"File changed since review: {path.name}")
        output.write(prepared.prefix)
        while block := stream.read(262144):
            cancel.check()
            digest.update(block)
            audio_digest.update(block)
            output.write(block)
        output.flush()
        os.fsync(output.fileno())
    if digest.hexdigest() != expected_sha256:
        raise ValueError(f"File changed since review: {path.name}")

    actual = _check_tags(path, destination, prepared)
    assert isinstance(actual, PrefixTags)
    checked = hashlib.sha256()
    with destination.open("rb") as stream:
        stream.seek(actual.audio_start)
        while block := stream.read(262144):
            cancel.check()
            checked.update(block)
    if checked.digest() != audio_digest.digest():
        raise ValueError(f"Tag update changed the compressed audio: {path.name}")
    os.chmod(destination, path.stat().st_mode & 0o777)


def _check_tags(path: Path, destination: Path, prepared: PreparedTags) -> FileTags:
    actual = inspect_tags(destination)
    expected = prepared.tags
    if actual.byte_count > MAX_METADATA_BYTES:
        raise ValueError("Updated metadata exceeds 32 MiB")
    if grouped_tags(actual.tags.values) != grouped_tags(expected.values) or Counter(
        actual.tags.pictures
    ) != Counter(expected.pictures):
        raise ValueError(
            f"Tag update did not preserve the requested values: {path.name}"
        )
    return actual
