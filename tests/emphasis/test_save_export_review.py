"""Save As and selection export must use the current snapshot's emphasis."""

from pathlib import Path

import pytest
from audio_codecs.helpers import decode, encode, pcm
from playback.test_playback import Output
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.application.editor.files import open_document
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis_tags import EMPHASIS_FIELDS
from openaudiocopy.core.playback.emphasis import stream_audible
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.editor import commands
from openaudiocopy.ui.editor.window import EditorWindow


@pytest.mark.parametrize("suffix", [".flac", ".m4a", ".wav"])
@pytest.mark.parametrize("export_selection", [False, True])
def test_save_as_and_selection_export_do_not_restore_deleted_flags(
    tmp_path: Path,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    export_selection: bool,
) -> None:
    source_path = tmp_path / "source.flac"
    tags = AudioTags(
        (
            ("TITLE", "Keep title"),
            ("GENRE", "Jazz"),
            ("GENRE", "Rock"),
            (
                "OAC_EMPHASIS_RANGES",
                '[[0,1000,"present"],[1000,6000,"absent"]]',
            ),
        )
    )
    encode(source_path, OutputPreset(), pcm(6000), tags)
    original_file = source_path.read_bytes()
    destination_path = tmp_path / ("output" + suffix)
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_args: (str(destination_path), "FLAC audio (*.flac)"),
    )
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
    )
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *_args: QMessageBox.StandardButton.Save
    )
    monkeypatch.setattr(commands, "_clipboard", None)
    service = PlaybackService(output_factory=Output)
    editor = EditorWindow(source_path, service, working_directory=tmp_path)
    qtbot.addWidget(editor)
    editor.show()
    token = CancellationToken()
    try:
        qtbot.waitUntil(
            lambda: editor.document is not None and not editor.busy,
            timeout=10000,
        )
        document = editor.document
        assert document is not None
        replacement = pcm(2500)[::-1]
        clipboard = document.storage.append((replacement,), 2500, token)
        monkeypatch.setattr(commands, "_clipboard", clipboard)
        editor.select(0, 6000)
        editor.commands.delete()
        editor.commands.paste()
        assert document.snapshot.emphasis == ()

        editor.select(500, 1500)
        editor.save_file(save_as=not export_selection, selection=export_selection)
        qtbot.waitUntil(lambda: not editor.runner.busy, timeout=10000)
        assert editor.status.text().startswith("Saved and checked:")
        assert source_path.read_bytes() == original_file
        expected = replacement[2000:6000] if export_selection else replacement
        assert decode(destination_path) == expected
        expected_path = source_path if export_selection else destination_path
        assert document.path == expected_path
        assert document.modified == export_selection

        saved_tags = read_file_metadata(destination_path).tags
        assert not any(name.upper() in EMPHASIS_FIELDS for name, _ in saved_tags.values)
        if suffix != ".wav":
            assert ("TITLE", "Keep title") in saved_tags.values
            assert tuple(v for k, v in saved_tags.values if k == "GENRE") == (
                "Jazz",
                "Rock",
            )

        reopened = open_document(destination_path, token, working_directory=tmp_path)
        assert reopened.snapshot.emphasis == ()
        frames = len(expected) // 4
        assert reopened.snapshot.read(0, frames, token) == expected
        source = FileSource.inspect(destination_path)
        states = source.emphasis_regions(token)
        assert states == (EmphasisRegion(0, frames, Emphasis.UNKNOWN),)
        actual = bytearray()
        stream_audible(
            source,
            (SampleRange(SampleFramePosition(0), SampleFramePosition(frames)),),
            states,
            token,
            actual.extend,
        )
        assert actual == expected
    finally:
        editor.reject()
        qtbot.waitUntil(lambda: editor._dismissed, timeout=10000)
        qtbot.waitUntil(service.shutdown, timeout=10000)
