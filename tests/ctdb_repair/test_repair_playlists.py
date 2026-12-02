"""Playlist files follow the same repair publication and ownership checks as audio."""

import json
from pathlib import Path

import pytest
from support.ctdb_repair import setup_repair

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings


@pytest.mark.parametrize("mode", (OutputMode.TRACKS, OutputMode.IMAGE))
@pytest.mark.parametrize("encoded", (False, True))
def test_ctdb_repair_publishes_playlists_separately_from_cues(
    tmp_path: Path, mode: OutputMode, encoded: bool
) -> None:
    # Kept WAV files share the first preset's playlist; a second preset in
    # its own folder has its own.
    encodings = (OutputPreset(), OutputPreset(identifier="second", folder="Second"))
    proposal = setup_repair(
        tmp_path,
        mode,
        encodings=encodings if encoded else (),
        keep_wave=encoded,
        playlist=PlaylistSettings(enabled=True),
    )
    original = proposal.context.original
    assert len(original.playlists) == (2 if encoded else 1)
    before = {path: path.read_bytes() for path in original.playlists}

    outcome = apply_repair(proposal, CancellationToken())
    assert outcome.cue_sheets == original.cue_sheets
    assert outcome.playlists == original.playlists
    assert set(outcome.playlists).isdisjoint(outcome.cue_sheets)
    assert all(path.read_bytes() == content for path, content in before.items())
    outputs = {item.path: item for item in outcome.outputs}
    for playlist in outcome.playlists:
        lines = playlist.read_text(encoding="utf-8").splitlines()
        assert lines[0] == "#EXTM3U"
        entries = lines[1:]
        assert len(entries) == 2 * len(proposal.context.plan.output.files)
        for description, filename in zip(entries[::2], entries[1::2], strict=True):
            path = playlist.parent / filename
            assert path in outputs and path.is_file()
            assert description.startswith(
                f"#EXTINF:{outputs[path].digest.frames // 44100},"
            )

    # Private report paths are relative to the album folder, or a name alone
    # outside it.
    report = json.loads(outcome.report_path.read_text(encoding="utf-8"))
    root = proposal.context.plan.output_directory
    assert report["playlists"] == [
        path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        for path in outcome.playlists
    ]
    assert report["cue_sheets"] == [
        path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        for path in outcome.cue_sheets
    ]
    assert not list(root.glob(".repair-stage-*"))


@pytest.mark.parametrize("encoded", (False, True))
def test_changed_playlist_refuses_repair_without_replacing_audio(
    tmp_path: Path, encoded: bool
) -> None:
    proposal = setup_repair(
        tmp_path,
        encodings=(OutputPreset(),) if encoded else (),
        playlist=PlaylistSettings(enabled=True),
    )
    original = proposal.context.original
    audio = {item.path: item.path.read_bytes() for item in original.outputs}
    changed = original.playlists[0]
    changed.write_bytes(b"User changed the playlist after reviewing repair\n")

    with pytest.raises(ValueError, match="changed"):
        apply_repair(proposal, CancellationToken())

    assert all(path.read_bytes() == content for path, content in audio.items())
    assert changed.read_bytes() == b"User changed the playlist after reviewing repair\n"
    assert proposal.context.source.path.exists()
