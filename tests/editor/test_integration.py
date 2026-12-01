from pathlib import Path

from pytestqt.qtbot import QtBot
from support.playback import Output
from support.windows import record_finished

from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.effects import DC, Gain, render_effect
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.demo.editor import EditorExample, example_document
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.editor.inspection import ComparisonInspector


def region(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


def test_offline_example_edits_roundtrip_through_flac(tmp_path: Path) -> None:
    token = CancellationToken()
    doc = example_document(token, tmp_path)
    original = doc.snapshot
    assert original.read(0, 500, token) == EditorExample().read(0, 500, token)
    selected = region(8 * 44100, 10 * 44100)
    edit = doc.prepare(
        selected,
        render_effect(original, selected, DC(), token),
        selected.frames,
        "Remove DC offset",
        token,
    )
    doc.commit(edit)
    saved = save_audio(
        doc.snapshot, doc.metadata.tags, tmp_path / "example.flac", None, token
    )
    loaded = open_document(saved.path, token, working_directory=tmp_path)
    for start in range(0, original.frames, 16384):
        count = min(16384, original.frames - start)
        assert loaded.snapshot.read(start, count, token) == doc.snapshot.read(
            start, count, token
        )
    assert loaded.metadata.tags == doc.metadata.tags
    doc.undo()
    assert doc.snapshot is original


def test_comparison_inspection_links_samples_and_preserves_files(
    qtbot: QtBot, tmp_path: Path
) -> None:
    token = CancellationToken()
    doc = example_document(token, tmp_path)
    first_audio = doc.snapshot.slice(44100, 12000)
    first = save_audio(
        first_audio, doc.metadata.tags, tmp_path / "first.flac", None, token
    )
    changed = doc.prepare(
        region(44100, 56100),
        render_effect(doc.snapshot, region(44100, 56100), Gain(-6), token),
        12000,
        "Gain",
        token,
    )
    second_audio = changed.after.slice(44100, 12000)
    second = save_audio(
        second_audio, doc.metadata.tags, tmp_path / "second.flac", None, token
    )
    original_files = first.path.read_bytes(), second.path.read_bytes()
    playback = PlaybackService(output_factory=Output)
    dialog = ComparisonInspector(
        first.path, second.path, playback, offset=47, selection=region(1000, 2000)
    )
    dialog_finished = record_finished(dialog)

    def close(_widget: object) -> None:
        dialog.reject()
        qtbot.waitUntil(lambda: bool(dialog_finished), timeout=10000)
        qtbot.waitUntil(playback.shutdown, timeout=10000)

    qtbot.addWidget(dialog, before_close_func=close)
    dialog.show()
    qtbot.waitUntil(
        lambda: dialog.documents is not None and not dialog.busy, timeout=10000
    )
    assert dialog.views[0].canvas.selection == (1000, 2000)
    assert dialog.views[1].canvas.selection == (1047, 2047)
    dialog.select(1, 3047, 4047)
    assert dialog.views[0].canvas.selection == (3000, 4000)
    dialog.views[1].set_range(2047, 5047)
    qtbot.waitUntil(lambda: not dialog.busy, timeout=10000)
    assert (dialog.views[0].canvas.first, dialog.views[0].canvas.end) == (2000, 5000)
    assert first.path.read_bytes() == original_files[0]
    assert second.path.read_bytes() == original_files[1]

    assert dialog.documents is not None
    working_audio = tuple(document.storage.path for document in dialog.documents)
    dialog.play(0)
    qtbot.waitUntil(lambda: playback.busy)
    dialog.reject()
    qtbot.waitUntil(lambda: bool(dialog_finished))
    assert playback.source is None
    assert playback.playlist is None
    assert all(not path.exists() for path in working_audio)
