"""Reviewed profile imports save only native values, independently of the library."""

import hashlib
from collections.abc import Sequence
from pathlib import Path

from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.preferences.model import DrivePreset, Profile, SettingsSnapshot
from openaudiocopy.preferences.store import ProfileStore, profile_filename

from .eac.profiles import prepare_profile
from .model import DriveCandidate, ImportNote, ProfileImport


def read_profile(source: Path) -> ProfileImport:
    with source.open("rb") as stream:
        header = stream.read(16)

    if header.startswith(b"E\0A\0C\0V\0"):
        return prepare_profile(source)

    profile = load_profile(source)
    notes: list[ImportNote] = []
    drives = tuple(
        DriveCandidate(drive.name, drive.settings) for drive in profile.drives
    )
    if drives:
        notes.append(
            ImportNote(
                "Drive assignments",
                "Imported drive presets require a fresh device assignment.",
            )
        )
    return ProfileImport(
        profile.settings,
        drives,
        tuple(notes),
        profile.outputs,
    )


def target_fingerprint(store: ProfileStore, name: str) -> str | None:
    path = store.directory / profile_filename(name)
    if path.is_symlink():
        raise ValueError("Profile links are not supported")

    if not path.exists():
        return None

    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Existing profile exceeds the supported size")

    return hashlib.sha256(path.read_bytes()).hexdigest()


def commit_profile(
    store: ProfileStore,
    name: str,
    base: SettingsSnapshot,
    incoming: ProfileImport,
    selected: Sequence[str],
    drives: Sequence[DrivePreset],
    expected_fingerprint: str | None = None,
    *,
    include_outputs: bool = True,
) -> None:
    if any(key not in incoming.settings.values for key in selected):
        raise ValueError("Selected preference is absent from the import")

    if target_fingerprint(store, name) != expected_fingerprint:
        raise ValueError("The destination profile changed; review the import again")

    settings = base.with_changes(
        {key: incoming.settings.values[key] for key in selected}
    )
    outputs = store.preferences.output_presets
    if include_outputs and incoming.outputs is not None:
        outputs = incoming.outputs
    store.put(Profile(name, settings, tuple(drives), outputs))
