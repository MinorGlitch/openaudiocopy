"""Editor saves describe the current samples, including an empty emphasis map."""

import wave
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot
from support.codecs import decode, encode, pcm
from support.encoding import PNG
from support.playback import Output
from support.windows import record_finished

from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.audiofiles.metadata import FileMetadata, read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.effects import Gain, Reverse, render_effect
from openaudiocopy.core.loudness.tags import FIELDS
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    AudioPicture,
    AudioTags,
    OutputPreset,
)
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.emphasis import DeemphasisFilter
from openaudiocopy.core.pcm.emphasis_tags import EMPHASIS_FIELDS, with_emphasis
from openaudiocopy.core.playback.emphasis import stream_audible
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
    finished = {window: record_finished(window) for window in (source, destination)}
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
            qtbot.waitUntil(lambda window=window: bool(finished[window]), timeout=10000)
        qtbot.waitUntil(service.shutdown, timeout=10000)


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
    finished = {window: record_finished(window) for window in (source, destination)}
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
            qtbot.waitUntil(lambda window=window: bool(finished[window]), timeout=10000)
        qtbot.waitUntil(service.shutdown, timeout=10000)


def _range(first: int, last: int) -> SampleRange:
    return SampleRange(SampleFramePosition(first), SampleFramePosition(last))


def _metadata() -> AudioTags:
    return AudioTags(
        (
            ("ARTIST", "One"),
            ("ARTIST", "Two"),
            ("COMPOSER", "First"),
            ("COMPOSER", "Second"),
            ("COMMENT", "First line\nSecond line"),
            ("REPLAYGAIN_TRACK_GAIN", "-15.13 dB"),
            ("REPLAYGAIN_TRACK_PEAK", "0.9"),
        ),
        (AudioPicture(PNG, 3, "Front"), AudioPicture(PNG, 4, "Back")),
    )


def _check_metadata(tags: AudioTags) -> None:
    assert tags.pictures == _metadata().pictures
    assert tuple(
        pair for pair in tags.values if pair[0].upper() not in EMPHASIS_FIELDS
    ) == tuple(pair for pair in _metadata().values if pair[0] not in FIELDS)


@pytest.mark.parametrize("suffix", [".flac", ".m4a"])
@pytest.mark.parametrize("state", [None, *Emphasis])
def test_save_as_after_whole_replacement_keeps_only_current_state(
    tmp_path: Path, suffix: str, state: Emphasis | None
) -> None:
    token = CancellationToken()
    source = tmp_path / "original.flac"
    original_states = (
        EmphasisRegion(0, 3000, Emphasis.PRESENT),
        EmphasisRegion(3000, 6000, Emphasis.CORRECTED),
    )
    encode(
        source,
        OutputPreset(),
        pcm(6000),
        with_emphasis(_metadata(), original_states),
    )
    original_file = source.read_bytes()
    document = open_document(source, token, working_directory=tmp_path)
    document.silence(_range(0, 6000), 0)
    storage = PcmStorage(tmp_path)
    incoming = pcm(2000)[::-1]
    snapshot = storage.append((incoming,), 2000, token)
    expected = () if state is None else (EmphasisRegion(0, 2000, state),)
    snapshot = replace(snapshot, emphasis=expected)
    document.splice(_range(0, 0), snapshot, "Paste")
    assert document.snapshot.emphasis == expected

    destination = tmp_path / ("saved-as" + suffix)
    save_audio(document.snapshot, document.metadata.tags, destination, None, token)
    assert source.read_bytes() == original_file
    assert decode(destination) == incoming
    saved = open_document(destination, token, working_directory=tmp_path)
    assert saved.snapshot.emphasis == expected
    tags = read_file_metadata(destination).tags
    _check_metadata(tags)
    if state is None:
        assert not any(key.upper() in EMPHASIS_FIELDS for key, _ in tags.values)
    elif state in (Emphasis.UNKNOWN, Emphasis.CONFLICT):
        assert ("PRE_EMPHASIS", state.value) in tags.values
    elif state == Emphasis.CORRECTED:
        assert ("DEEMPHASIS", "50/15us") in tags.values


@pytest.mark.parametrize("suffix", [".flac", ".m4a"])
@pytest.mark.parametrize("selected", [_range(1500, 4500), _range(2500, 3500)])
def test_selection_export_uses_file_relative_current_intervals(
    tmp_path: Path, suffix: str, selected: SampleRange
) -> None:
    token = CancellationToken()
    source = tmp_path / ("original" + suffix)
    regions = (
        EmphasisRegion(0, 2000, Emphasis.PRESENT),
        EmphasisRegion(2000, 4000, Emphasis.UNKNOWN),
        EmphasisRegion(4000, 6000, Emphasis.CORRECTED),
    )
    preset = OutputPreset()
    if suffix == ".m4a":
        preset = OutputPreset(identifier="alac", settings=AlacSettings())
    audio = pcm(6000)
    encode(source, preset, audio, with_emphasis(_metadata(), regions))
    original = source.read_bytes()
    document = open_document(source, token, working_directory=tmp_path)
    selection = document.snapshot.slice(selected.start, selected.frames)
    destination = tmp_path / ("selection" + suffix)
    save_audio(selection, document.metadata.tags, destination, None, token)
    saved = open_document(destination, token, working_directory=tmp_path)
    assert saved.snapshot.emphasis == selection.emphasis
    assert decode(destination) == audio[selected.start * 4 : selected.end * 4]
    _check_metadata(saved.metadata.tags)
    assert source.read_bytes() == original
    assert document.snapshot.emphasis == regions


def test_empty_audio_refuses_save_without_changing_destination(tmp_path: Path) -> None:
    token = CancellationToken()
    destination = tmp_path / "existing.flac"
    original = b"Retain this existing output"
    destination.write_bytes(original)
    storage = PcmStorage(tmp_path)
    empty = storage.append((), 0, token)
    with pytest.raises(ValueError, match="There is no audio to save"):
        save_audio(empty, _metadata(), destination, None, token)
    assert destination.read_bytes() == original
    assert not tuple(tmp_path.glob(".oac-save-*"))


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
    editor_finished = record_finished(editor)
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
        qtbot.waitUntil(lambda: bool(editor_finished), timeout=10000)
        qtbot.waitUntil(service.shutdown, timeout=10000)
