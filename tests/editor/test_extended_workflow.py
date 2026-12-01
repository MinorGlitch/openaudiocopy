"""New commands use the ordinary worker, preview, history and output paths."""

import struct
import wave
from dataclasses import replace
from pathlib import Path
from threading import get_ident

import pytest
from PySide6.QtWidgets import QDialog, QFileDialog
from pytestqt.qtbot import QtBot
from support.editor import editor as editor
from support.editor import region
from support.editor import sound_file as sound_file

from openaudiocopy.application.editor.clipboard import prepare_mix
from openaudiocopy.application.editor.document import AudioDocument, Edit
from openaudiocopy.audiofiles.metadata import FileMetadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.editor.effects import Echo, NoiseReduction, Smooth
from openaudiocopy.core.editor.mixing import Mix
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.spectral.model import Progress
from openaudiocopy.ui.editor import clipboard_tools
from openaudiocopy.ui.editor.extended_parameters import choose_delay, choose_mix
from openaudiocopy.ui.editor.window import EditorWindow


def wait_preview(editor: EditorWindow, qtbot: QtBot) -> None:
    qtbot.waitUntil(lambda: not editor.working(), timeout=10000)
    assert editor.preview is not None, editor.status.text()


def test_mix_worker_preview_apply_undo_and_replaygain(
    editor: EditorWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert editor.document is not None
    document = editor.document
    document.metadata = replace(
        document.metadata,
        tags=AudioTags(values=(("REPLAYGAIN_TRACK_GAIN", "-8 dB"),)),
    )
    before = document.snapshot
    source_bytes = editor.document.path.read_bytes() if editor.document.path else b""
    editor.select(0, 4)
    editor.commands.copy()
    editor.select(100, 104)
    calls = []
    original = clipboard_tools.prepare_mix

    def worker(
        document: AudioDocument,
        clipboard: AudioSnapshot,
        selected: SampleRange,
        settings: Mix,
        cancel: CancellationToken,
        progress: Progress | None = None,
    ) -> Edit:
        calls.append(get_ident())
        return original(document, clipboard, selected, settings, cancel, progress)

    monkeypatch.setattr(clipboard_tools, "prepare_mix", worker)
    monkeypatch.setattr(clipboard_tools, "choose_mix", lambda *_: Mix(channels=1))
    editor.clipboard_tools.mix()
    wait_preview(editor, qtbot)
    assert calls and calls != [get_ident()]
    assert document.snapshot is before
    assert editor.preview is not None
    data = editor.preview.after.read(98, 8, CancellationToken())
    expected = [(i, -i) for i in range(98, 106)]
    expected[2:6] = [(50 + i, -100 - i) for i in range(4)]
    assert data == b"".join(struct.pack("<hh", *pair) for pair in expected)
    editor.commands.apply_preview()
    assert not document.metadata.tags.values
    after = document.snapshot
    editor.commands.undo()
    assert document.snapshot is before
    editor.commands.redo()
    assert document.snapshot is after
    assert document.path is not None
    assert document.path.read_bytes() == source_bytes


def test_find_replace_reports_placement_and_never_applies_automatically(
    editor: EditorWindow, qtbot: QtBot
) -> None:
    assert editor.document is not None
    before = editor.document.snapshot
    editor.select(100, 200)
    editor.commands.copy()
    editor.select(400, 600)
    editor.clipboard_tools.find_replace()
    wait_preview(editor, qtbot)
    assert editor.document.snapshot is before
    assert editor.selected_region() == region(100, 200)
    assert "Exact prefix match" in editor.status.text()
    assert editor.preview is not None
    assert editor.preview.after.read(
        0, before.frames, CancellationToken()
    ) == before.read(0, before.frames, CancellationToken())


def test_noise_profile_roundtrip_residual_export_and_audition(
    editor: EditorWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert editor.document is not None
    editor.select(500, 5500)
    editor.commands.capture_noise()
    qtbot.waitUntil(lambda: not editor.working(), timeout=10000)
    profile = editor.noise_profile
    assert profile is not None
    profile_path = tmp_path / "profile.oacnoise"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_: (str(profile_path), "")
    )
    editor.noise_tools.save_profile()
    qtbot.waitUntil(lambda: not editor.working(), timeout=10000)
    assert profile_path.exists()
    editor.noise_profile = None
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *_: (str(profile_path), "")
    )
    editor.noise_tools.load_profile()
    qtbot.waitUntil(lambda: not editor.working(), timeout=10000)
    assert editor.noise_profile == profile
    assert editor._noise_mark is None

    before = editor.document.snapshot
    editor.select(500, 5500)
    editor.commands.preview_effect(
        "Noise reduction", NoiseReduction(profile, channels=1)
    )
    wait_preview(editor, qtbot)
    preview = editor.preview
    assert preview is not None
    output = tmp_path / "removed.wav"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(output), ""))
    editor.noise_tools.removed_noise(export=True)
    qtbot.waitUntil(lambda: not editor.working(), timeout=10000)
    assert output.exists(), editor.status.text()
    with wave.open(str(output)) as stream:
        assert stream.getnframes() == 5000
        actual = tuple(struct.iter_unpack("<hh", stream.readframes(5000)))
    old = tuple(struct.iter_unpack("<hh", before.read(500, 5000, CancellationToken())))
    new = tuple(
        struct.iter_unpack("<hh", preview.after.read(500, 5000, CancellationToken()))
    )
    assert actual == tuple(
        (max(-32768, min(32767, a[0] - b[0])), 0) for a, b in zip(old, new, strict=True)
    )
    assert editor.document.snapshot is before
    assert editor.preview is preview
    stored = editor.document.storage.frames
    editor.noise_tools.removed_noise()
    qtbot.waitUntil(lambda: not editor.working(), timeout=10000)
    assert editor.document.storage.frames == stored
    assert editor.playback.playlist is not None
    assert editor.playback.playlist.ranges == (region(500, 5500),)
    assert editor._playing is not None and editor._playing.frames == before.frames
    editor.stop()
    editor.commands.discard_preview()
    assert editor.noise_tools.removed is None


def test_peak_selection_includes_last_frame(editor: EditorWindow, qtbot: QtBot) -> None:
    editor.commands.find_peak()
    qtbot.waitUntil(lambda: not editor.working(), timeout=10000)
    assert editor.selected_region() == region(15996, 16000)
    assert editor._inspection_mark is not None
    assert editor._inspection_mark.start == 15999


@pytest.mark.parametrize("name", ["Echo", "Phaser", "Flanger", "Reverb"])
def test_delay_controls_produce_valid_channel_settings(
    editor: EditorWindow, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(QDialog, "exec", lambda _: QDialog.DialogCode.Accepted)
    effect = choose_delay(name, 2, editor)
    assert effect is not None and effect.channels == 2
    mix = choose_mix(1, editor)
    assert mix == Mix(original_end=0.5, clipboard_end=0.5, channels=1)


def test_mix_preserves_uncertain_and_conflicting_emphasis(editor: EditorWindow) -> None:
    assert editor.document is not None
    original = editor.document.snapshot
    emphasized = replace(
        original, emphasis=(EmphasisRegion(0, original.frames, Emphasis.PRESENT),)
    )
    doc = AudioDocument(editor.document.storage, emphasized, FileMetadata(AudioTags()))
    incoming = original.slice(0, 100)
    edit = prepare_mix(doc, incoming, region(100, 200), Mix(), CancellationToken())
    assert edit.after.emphasis[1] == EmphasisRegion(100, 200, Emphasis.UNKNOWN)
    incoming = replace(incoming, emphasis=(EmphasisRegion(0, 100, Emphasis.ABSENT),))
    edit = prepare_mix(doc, incoming, region(100, 200), Mix(), CancellationToken())
    assert edit.after.emphasis[1] == EmphasisRegion(100, 200, Emphasis.CONFLICT)


@pytest.mark.parametrize(
    "effect", [Smooth(channels=2), Echo(delay_frames=100, channels=1)]
)
def test_temporal_effect_does_not_reuse_one_emphasis_flag_for_mixed_audio(
    editor: EditorWindow, qtbot: QtBot, effect: Smooth | Echo
) -> None:
    assert editor.document is not None
    original = editor.document.snapshot
    editor.document.snapshot = replace(
        original,
        emphasis=(
            EmphasisRegion(0, 100, Emphasis.PRESENT),
            EmphasisRegion(100, original.frames, Emphasis.ABSENT),
        ),
    )
    editor.select(100, 200)
    editor.commands.preview_effect("Effect", effect)
    wait_preview(editor, qtbot)
    assert editor.preview is not None
    end = 102 if isinstance(effect, Smooth) else 200
    assert editor.preview.after.emphasis[1] == EmphasisRegion(
        100, end, Emphasis.CONFLICT
    )


@pytest.mark.parametrize("use_example", [False, True])
def test_failed_repair_intent_does_not_follow_another_file(
    editor: EditorWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sound_file: Path,
    use_example: bool,
) -> None:
    from openaudiocopy.core.editor.effects import GlitchRepair

    editor.initial_effect = GlitchRepair()
    editor.initial_selection = region(400, 900)
    editor.load(tmp_path / "missing.wav")
    qtbot.waitUntil(lambda: not editor.working(), timeout=10000)
    assert editor.initial_effect is None
    if use_example:
        editor.load_example()
    else:
        monkeypatch.setattr(
            QFileDialog, "getOpenFileName", lambda *_: (str(sound_file), "")
        )
        editor.open_file()
    qtbot.waitUntil(lambda: not editor.working(), timeout=10000)
    assert editor.document is not None
    assert editor.preview is None
