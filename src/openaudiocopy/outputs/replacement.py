"""Replace one job's outputs as a rollback-capable group, without version copies."""

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.control import CancellationToken


def file_sha256(path: Path, cancel: CancellationToken) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while data := stream.read(262144):
            cancel.check()
            digest.update(data)
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class Replacement:
    staged: Path
    destination: Path
    expected_sha256: str | None


class RollbackError(OSError):
    """The caller must retain the staging directory containing original links."""


def replace_outputs(
    replacements: tuple[Replacement, ...], staging: Path, cancel: CancellationToken
) -> None:
    destinations = tuple(item.destination for item in replacements)
    if len(set(destinations)) != len(destinations):
        raise ValueError("Output replacement contains duplicate destinations")
    rollback = staging / "rollback"
    rollback.mkdir()
    originals: dict[Path, Path] = {}
    committed: list[Path] = []
    try:
        for index, item in enumerate(replacements):
            cancel.check()
            if item.expected_sha256 is None:
                if item.destination.exists() or item.destination.is_symlink():
                    raise FileExistsError(item.destination)
            else:
                if item.destination.is_symlink():
                    raise ValueError("Cannot replace a redirected output file")
                saved = rollback / str(index)
                os.link(item.destination, saved)
                originals[item.destination] = saved
                if file_sha256(saved, cancel) != item.expected_sha256:
                    raise ValueError(
                        f"Output changed since repair review: {item.destination.name}"
                    )

        for item in replacements:
            cancel.check()
            if item.expected_sha256 is None:
                os.link(item.staged, item.destination)
            else:
                if file_sha256(item.destination, cancel) != item.expected_sha256:
                    raise ValueError(
                        f"Output changed before replacement: {item.destination.name}"
                    )
                os.replace(item.staged, item.destination)
            committed.append(item.destination)
    except BaseException:
        failures = []
        for destination in reversed(committed):
            try:
                if destination in originals:
                    os.replace(originals[destination], destination)
                else:
                    destination.unlink()
            except OSError as error:
                failures.append(str(error))
        if failures:
            raise RollbackError(
                f"Output rollback needs attention; originals remain in {rollback}: "
                + "; ".join(failures)
            ) from None
        raise
