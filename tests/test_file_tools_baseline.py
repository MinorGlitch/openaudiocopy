"""File tools show working controls separately from editable plans and results."""

from collections.abc import Callable
from pathlib import Path
from threading import Event

import pytest
from comparison.test_ui import inputs
from playback.test_playback import player
from pytestqt.qtbot import QtBot
from splitting.test_split import fixture
from test_selected_extraction_ui import make_window

from openaudiocopy.application.comparison import CompareProgress, FileComparison
from openaudiocopy.core.comparison.model import CompareOptions
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.ui.workflows import compare_audio, convert_audio, split_audio


def test_comparison_separates_progress_from_paired_results(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, _, _ = inputs(tmp_path)
    entered, release = Event(), Event()
    compare = compare_audio.compare_files

    def delayed(
        a: Path,
        b: Path,
        options: CompareOptions,
        cancel: CancellationToken,
        progress: Callable[[CompareProgress], None],
    ) -> FileComparison:
        entered.set()
        assert release.wait(5)
        return compare(a, b, options, cancel, progress)

    monkeypatch.setattr(compare_audio, "compare_files", delayed)
    with player(qtbot) as (service, _outputs):
        dialog = compare_audio.CompareAudioDialog(first, second, service)
        qtbot.addWidget(dialog)
        dialog.show()
        try:
            qtbot.waitUntil(entered.is_set)
            assert dialog.progress.isVisible()
            assert dialog.cancel_button.isVisible()
            assert not dialog.positions.isVisible()
            assert not dialog.options.isVisible()
            assert not dialog.play_first.isVisible()
        finally:
            release.set()
        qtbot.waitUntil(lambda: dialog.comparison is not None)
        assert not dialog.progress.isVisible()
        assert dialog.positions.isVisible()
        assert dialog.positions.columnCount() == 4
        assert not dialog.options.isVisible()
        dialog.options_button.click()
        assert dialog.options.isVisible()
        assert dialog.detect.isEnabled()
        row = dialog.positions.topLevelItem(1)
        assert row is not None
        assert ":" in row.text(1) and ":" in row.text(3)
        assert "Samples" in row.toolTip(1)
        dialog.close()


@pytest.mark.parametrize("operation", ("convert", "split"))
def test_output_jobs_hide_edit_controls_after_starting(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    cue = fixture(tmp_path, "single")
    window = make_window(qtbot, tmp_path)
    entered, release = Event(), Event()
    module = convert_audio if operation == "convert" else split_audio
    name = "run_conversion" if operation == "convert" else "run_split"
    run = getattr(module, name)

    def delayed(*args: object, **kwargs: object) -> object:
        entered.set()
        assert release.wait(5)
        return run(*args, **kwargs)

    monkeypatch.setattr(module, name, delayed)
    if operation == "convert":
        dialog = convert_audio.ConvertAudioDialog(
            (tmp_path / "image.wav",),
            tmp_path,
            window.controller.settings,
            window.controller.workspaces.current.encoders,
            window,
        )
    else:
        dialog = split_audio.SplitAudioDialog(
            cue,
            tmp_path,
            SplitMode.CORRECTED,
            window.controller.settings,
            window.controller.workspaces.current.encoders,
            window,
        )
    window.show_document_window(dialog)
    try:
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        assert dialog.options.isVisible()
        assert dialog.files.isVisible()
        assert not dialog.progress.isVisible()
        dialog.start_button.click()
        try:
            qtbot.waitUntil(entered.is_set)
            assert not dialog.options.isVisible()
            assert not dialog.files.isVisible()
            assert not dialog.start_button.isVisible()
            assert dialog.progress.isVisible()
        finally:
            release.set()
        qtbot.waitUntil(lambda: not dialog.busy, timeout=10000)
        assert not dialog.options.isVisible()
        assert dialog.files.isVisible()
        assert not dialog.progress.isVisible()
        assert not dialog.start_button.isVisible()
        assert "Completed" in dialog.status.text()
        dialog.accept()
    finally:
        release.set()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize("operation", ("convert", "split"))
def test_file_job_entrypoint_preserves_main_window_and_waits_on_shutdown(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    cue = fixture(tmp_path, "single")
    window = make_window(qtbot, tmp_path)
    entered, finished = Event(), Event()
    module = convert_audio if operation == "convert" else split_audio
    prepare = "prepare_conversion" if operation == "convert" else "prepare_split"

    def waiting(*args: object, **kwargs: object) -> None:
        cancel = next(arg for arg in args if isinstance(arg, CancellationToken))
        entered.set()
        try:
            while True:
                cancel.wait(0.01)
        finally:
            finished.set()

    monkeypatch.setattr(module, prepare, waiting)
    monkeypatch.setattr(
        module.QFileDialog,
        "getOpenFileNames",
        lambda *_: ([str(tmp_path / "image.wav")], ""),
    )
    monkeypatch.setattr(
        module.QFileDialog, "getOpenFileName", lambda *_: (str(cue), "")
    )
    monkeypatch.setattr(
        module.QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path)
    )

    command = "compress_wavs" if operation == "convert" else "split_corrected"
    try:
        window.controller.execute(command)
        qtbot.waitUntil(entered.is_set)
        assert window.active_dialog is None
        assert len(window.document_windows) == 1
        dialog = window.document_windows[0]
        window.disc_removed("another insertion")
        assert dialog.isVisible()
        assert not finished.is_set()

        window.close()
        qtbot.waitUntil(finished.is_set)
        qtbot.waitUntil(lambda: not window.isVisible())
        assert not window.document_windows
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
