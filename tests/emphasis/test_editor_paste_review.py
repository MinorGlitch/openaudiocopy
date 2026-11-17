"""Independent checks that pasted audio carries its own emphasis state."""

import wave
from dataclasses import replace
from pathlib import Path

import pytest
from audio_codecs.helpers import encode, pcm
from playback.test_playback import Output
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.audiofiles.metadata import FileMetadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.effects import Gain, Reverse, render_effect
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import DeemphasisFilter
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.editor import commands
from openaudiocopy.ui.editor.window import EditorWindow


def selection(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


@pytest.mark.parametrize("state", list(Emphasis))
def test_whole_replacement_does_not_reuse_destination_state(
    tmp_path: Path, state: Emphasis
) -> None:
    token = CancellationToken()
    storage = PcmStorage(tmp_path)
    source = storage.append((pcm(2000),), 2000, token)
    original = replace(source, emphasis=(EmphasisRegion(0, 2000, state),))
    document = AudioDocument(storage, original, FileMetadata(AudioTags()))
    incoming = storage.append((pcm(2000)[::-1],), 2000, token)
    document.splice(selection(0, 2000), incoming, "Paste")
    assert document.snapshot.emphasis == (EmphasisRegion(0, 2000, Emphasis.UNKNOWN),)
    path = tmp_path / "whole.flac"
    save_audio(document.snapshot, document.metadata.tags, path, None, token)
    loaded = open_document(path, token, working_directory=tmp_path)
    assert loaded.snapshot.emphasis == document.snapshot.emphasis
    assert loaded.snapshot.read(0, 2000, token) == incoming.read(0, 2000, token)
    document.undo()
    assert document.snapshot is original
    document.redo()
    assert document.snapshot.emphasis == (EmphasisRegion(0, 2000, Emphasis.UNKNOWN),)


def test_effects_retain_or_move_emphasis_explicitly(tmp_path: Path) -> None:
    token = CancellationToken()
    storage = PcmStorage(tmp_path)
    source = storage.append((pcm(6000),), 6000, token)
    original = replace(
        source,
        emphasis=(
            EmphasisRegion(0, 2000, Emphasis.PRESENT),
            EmphasisRegion(2000, 4000, Emphasis.UNKNOWN),
            EmphasisRegion(4000, 6000, Emphasis.CORRECTED),
        ),
    )
    document = AudioDocument(storage, original, FileMetadata(AudioTags()))
    selected = selection(1000, 5000)
    gain = Gain(db=-3)
    document.commit(
        document.prepare(
            selected,
            render_effect(original, selected, gain, token),
            selected.frames,
            "Gain",
            token,
            effect=gain,
        )
    )
    assert document.snapshot.emphasis == original.emphasis
    document.undo()
    reverse = Reverse()
    document.commit(
        document.prepare(
            selected,
            render_effect(original, selected, reverse, token),
            selected.frames,
            "Reverse",
            token,
            effect=reverse,
        )
    )
    assert document.snapshot.emphasis == (
        EmphasisRegion(0, 1000, Emphasis.PRESENT),
        EmphasisRegion(1000, 2000, Emphasis.CORRECTED),
        EmphasisRegion(2000, 4000, Emphasis.UNKNOWN),
        EmphasisRegion(4000, 5000, Emphasis.PRESENT),
        EmphasisRegion(5000, 6000, Emphasis.CORRECTED),
    )


def test_copied_mixed_states_keep_their_source_positions(tmp_path: Path) -> None:
    token = CancellationToken()
    storage = PcmStorage(tmp_path)
    audio = storage.append((pcm(6000),), 6000, token)
    destination = replace(audio, emphasis=(EmphasisRegion(0, 6000, Emphasis.PRESENT),))
    incoming = replace(
        audio.slice(0, 3000),
        emphasis=(
            EmphasisRegion(0, 1000, Emphasis.CORRECTED),
            EmphasisRegion(1000, 2000, Emphasis.CONFLICT),
            EmphasisRegion(2000, 3000, Emphasis.ABSENT),
        ),
    ).slice(500, 2000)
    assert incoming.emphasis == (
        EmphasisRegion(0, 500, Emphasis.CORRECTED),
        EmphasisRegion(500, 1500, Emphasis.CONFLICT),
        EmphasisRegion(1500, 2000, Emphasis.ABSENT),
    )
    updated = destination.replace(selection(2000, 4000), incoming)
    assert updated.emphasis == (
        EmphasisRegion(0, 2000, Emphasis.PRESENT),
        EmphasisRegion(2000, 2500, Emphasis.CORRECTED),
        EmphasisRegion(2500, 3500, Emphasis.CONFLICT),
        EmphasisRegion(3500, 4000, Emphasis.ABSENT),
        EmphasisRegion(4000, 6000, Emphasis.PRESENT),
    )
    original = audio.read(0, 6000, token)
    assert updated.read(0, 6000, token) == (
        original[:8000] + original[2000:10000] + original[16000:]
    )


@pytest.mark.parametrize("replacement_size", [1999, 2000, 2001])
def test_actual_copy_paste_from_untagged_wave_keeps_unknown_audio_unfiltered(
    tmp_path: Path,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    replacement_size: int,
) -> None:
    token = CancellationToken()
    original_pcm = pcm(6000)
    incoming_pcm = pcm(4000)[::-1]
    source_path = tmp_path / "incoming.wav"
    with wave.open(str(source_path), "wb") as file:
        file.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        file.writeframes(incoming_pcm)
    destination_path = tmp_path / "original.flac"
    encode(
        destination_path,
        OutputPreset(),
        original_pcm,
        AudioTags((("PRE_EMPHASIS", "1"),)),
    )
    monkeypatch.setattr(commands, "_clipboard", None)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
    )
    sink = Output()
    service = PlaybackService(output_factory=lambda: sink)
    source = EditorWindow(source_path, service, working_directory=tmp_path)
    destination = EditorWindow(destination_path, service, working_directory=tmp_path)
    for window in (source, destination):
        qtbot.addWidget(window)
        window.show()
    try:
        qtbot.waitUntil(
            lambda: all(
                w.document is not None and not w.busy for w in (source, destination)
            ),
            timeout=10000,
        )
        source.select(1000, 3000)
        source.commands.copy()
        assert commands._clipboard is not None
        assert commands._clipboard.emphasis == ()
        destination.select(2000, 2000 + replacement_size)
        destination.commands.paste()
        assert destination.document is not None
        snapshot = destination.document.snapshot
        assert snapshot.emphasis == (
            EmphasisRegion(0, 2000, Emphasis.PRESENT),
            EmphasisRegion(2000, 4000, Emphasis.UNKNOWN),
            EmphasisRegion(4000, 8000 - replacement_size, Emphasis.PRESENT),
        )
        destination.select(0, snapshot.frames)
        destination.play()
        qtbot.waitUntil(lambda: sink.closed and not service.busy, timeout=10000)
        expected = (
            DeemphasisFilter().process(original_pcm[:8000])
            + incoming_pcm[4000:12000]
            + DeemphasisFilter().process(original_pcm[(2000 + replacement_size) * 4 :])
        )
        assert bytes(sink.pcm) == expected
        destination.commands.undo()
        assert destination.document.snapshot.emphasis == (
            EmphasisRegion(0, 6000, Emphasis.PRESENT),
        )
        destination.commands.redo()
        assert destination.document.snapshot is snapshot
        destination.save_file()
        qtbot.waitUntil(lambda: not destination.runner.busy, timeout=10000)
        assert not destination.document.modified
        reopened = open_document(destination_path, token, working_directory=tmp_path)
        assert reopened.snapshot.emphasis == snapshot.emphasis
        assert reopened.snapshot.read(0, snapshot.frames, token) == snapshot.read(
            0, snapshot.frames, token
        )
    finally:
        service.stop()
        qtbot.waitUntil(lambda: not service.busy, timeout=10000)
        for window in (source, destination):
            window.reject()
            qtbot.waitUntil(lambda window=window: window._dismissed, timeout=10000)
        qtbot.waitUntil(service.shutdown, timeout=10000)
