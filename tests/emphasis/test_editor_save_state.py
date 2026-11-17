"""Editor saves describe the current samples, including an empty emphasis map."""

import wave
from pathlib import Path

import pytest
from audio_codecs.helpers import decode, encode, pcm
from playback.test_playback import Output
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.application.editor.files import open_document
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AlacSettings, AudioTags, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis_tags import EMPHASIS_FIELDS
from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.editor import commands
from openaudiocopy.ui.editor.window import EditorWindow


@pytest.mark.parametrize("suffix", [".flac", ".m4a"])
@pytest.mark.parametrize(
    "original_flags",
    [
        (("PRE_EMPHASIS", "1"),),
        (("PRE_EMPHASIS", "0"), ("DEEMPHASIS", "50/15us")),
        (
            (
                "OAC_EMPHASIS_RANGES",
                '[[0,3000,"present"],[3000,6000,"absent"]]',
            ),
        ),
    ],
    ids=["emphasized", "corrected", "mixed"],
)
def test_delete_all_paste_and_save_uses_current_emphasis(
    tmp_path: Path,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    original_flags: tuple[tuple[str, str], ...],
) -> None:
    token = CancellationToken()
    original_pcm = pcm(6000)
    incoming_pcm = pcm(2000)[::-1]
    source_path = tmp_path / "incoming.wav"
    with wave.open(str(source_path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(incoming_pcm)

    destination_path = tmp_path / ("original" + suffix)
    preset = OutputPreset()
    if suffix == ".m4a":
        preset = OutputPreset(identifier="alac", settings=AlacSettings())
    unrelated_tags = (("TITLE", "Keep this title"), ("GENRE", "One"), ("GENRE", "Two"))
    encode(
        destination_path,
        preset,
        original_pcm,
        AudioTags(unrelated_tags + original_flags),
    )

    monkeypatch.setattr(commands, "_clipboard", None)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
    )
    outputs: list[Output] = []

    def output() -> Output:
        sink = Output()
        outputs.append(sink)
        return sink

    service = PlaybackService(output_factory=output)
    source = EditorWindow(source_path, service, working_directory=tmp_path)
    destination = EditorWindow(destination_path, service, working_directory=tmp_path)
    for window in (source, destination):
        qtbot.addWidget(window)
        window.show()

    def save() -> None:
        destination.save_file()
        qtbot.waitUntil(lambda: not destination.runner.busy, timeout=10000)
        assert destination.document is not None
        assert not destination.document.modified
        assert destination.status.text().startswith("Saved and checked:")

    try:
        qtbot.waitUntil(
            lambda: all(
                w.document is not None and not w.busy for w in (source, destination)
            ),
            timeout=10000,
        )
        assert destination.document is not None
        original = destination.document.snapshot
        source.select(0, 2000)
        source.commands.copy()
        destination.select(0, 6000)
        destination.commands.delete()
        assert destination.document.snapshot.frames == 0
        destination.commands.paste()
        current = destination.document.snapshot
        assert current.frames == 2000
        assert current.emphasis == ()

        destination.play()
        qtbot.waitUntil(lambda: bool(outputs) and not service.busy, timeout=10000)
        assert bytes(outputs[-1].pcm) == incoming_pcm
        save()
        saved_tags = read_file_metadata(destination_path).tags
        assert not any(key.upper() in EMPHASIS_FIELDS for key, _ in saved_tags.values)
        assert (
            tuple(pair for pair in saved_tags.values if pair[0] in {"TITLE", "GENRE"})
            == unrelated_tags
        )
        assert decode(destination_path) == incoming_pcm
        reopened = open_document(destination_path, token, working_directory=tmp_path)
        assert reopened.snapshot.emphasis == ()
        assert reopened.snapshot.read(0, 2000, token) == incoming_pcm

        saved_source = FileSource.inspect(destination_path)
        assert saved_source.emphasis_regions(token) == (
            EmphasisRegion(0, 2000, Emphasis.UNKNOWN),
        )
        service.play(
            saved_source,
            Playlist(
                (SampleRange(SampleFramePosition(0), SampleFramePosition(2000)),),
                ("Reopened audio",),
            ),
        )
        qtbot.waitUntil(lambda: len(outputs) == 2 and not service.busy, timeout=10000)
        assert bytes(outputs[-1].pcm) == incoming_pcm

        destination.commands.undo()
        destination.commands.undo()
        assert destination.document.snapshot is original
        save()
        restored = open_document(destination_path, token, working_directory=tmp_path)
        assert restored.snapshot.emphasis == original.emphasis
        assert restored.snapshot.read(0, 6000, token) == original_pcm

        destination.commands.redo()
        destination.commands.redo()
        assert destination.document.snapshot is current
        save()
        redone = open_document(destination_path, token, working_directory=tmp_path)
        assert redone.snapshot.emphasis == ()
        assert redone.snapshot.read(0, 2000, token) == incoming_pcm
    finally:
        service.stop()
        qtbot.waitUntil(lambda: not service.busy, timeout=10000)
        for window in (source, destination):
            window.reject()
            qtbot.waitUntil(lambda window=window: window._dismissed, timeout=10000)
        qtbot.waitUntil(service.shutdown, timeout=10000)
