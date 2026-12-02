"""Exercise the image and CUE commands through their real worker dialogs."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.extraction_jobs import run_extraction
from support.outputs import image_drive

from openaudiocopy.application.cue_export import standalone_cue_sheets
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.cue import cue_bytes
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


def _window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    window.controller.load_drive(image_drive())
    return window


def test_image_command_ignores_track_checkboxes_and_writes_real_pair(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _window(qtbot, tmp_path)
    for track in window.controller.disc.tracks:
        track.checked = False
    monkeypatch.setattr(window.controller, "_choose_output_directory", lambda: tmp_path)

    window.controller.execute("image_wav")
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    assert dialog.plan.output_mode == OutputMode.IMAGE
    assert [track.source.number for track in dialog.plan.tracks] == [1, 2]
    assert dialog.plan.create_cue and dialog.plan.output.cue_sheets
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=10000)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED
    assert len(result.outputs) == len(result.cue_sheets) == 1
    assert result.outputs[0].path.is_file() and result.cue_sheets[0].is_file()


def test_track_cue_setting_is_frozen_with_the_plan(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = _window(qtbot, tmp_path)
    window.controller.settings.update({"tools/create_cue": True})
    dialog = window.controller.start_extraction(tmp_path)
    assert dialog.plan.output.cue_sheets[0].noncompliant
    assert "omitted" in "\n".join(dialog.plan.output.warnings)
    window.controller.settings.update({"tools/create_cue": False})
    assert dialog.plan.create_cue
    dialog.reject()


def test_unknown_indices_block_requested_cue_without_blocking_plain_copy(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = _window(qtbot, tmp_path)
    drive = image_drive()
    layout = replace(
        drive.layout,
        tracks=tuple(replace(t, indices_complete=False) for t in drive.layout.tracks),
    )
    window.controller.load_drive(VirtualDrive(layout, MemoryPcm(bytes(28 * 2352))))
    window.controller.settings.update({"tools/create_cue": True})
    with pytest.raises(ValueError, match="discovery"):
        window.controller.start_extraction(tmp_path)
    window.controller.settings.update({"tools/create_cue": False})
    dialog = window.controller.start_extraction(tmp_path)
    assert not dialog.plan.output.cue_sheets
    dialog.reject()


@pytest.mark.parametrize(
    ("command", "image", "policy"),
    [
        ("cue_single", True, GapPolicy.NEXT),
        ("cue_current", False, GapPolicy.PREVIOUS),
        ("cue_noncompliant", False, GapPolicy.PREVIOUS),
        ("cue_corrected", False, GapPolicy.NEXT),
        ("cue_leftout", False, GapPolicy.LEAVE_OUT),
    ],
)
def test_standalone_commands_save_without_wavs(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    image: bool,
    policy: GapPolicy,
) -> None:
    window = _window(qtbot, tmp_path)
    controller = window.controller
    for track in controller.disc.tracks:
        track.checked = False
    controller.settings.update({"drive/extraction/mode": "burst"})
    # The default FLAC preset is enabled, so the sheet names its files.
    plan = controller._plan_output(
        tmp_path,
        image=image,
        cue=True,
        gap_policy=policy,
        cue_only=True,
        compressed=True,
    )
    ((expected, folder),) = standalone_cue_sheets(plan)
    destination = tmp_path / "Chosen.cue"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "")
    )
    controller.execute(command)
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert folder == ()
    assert destination.read_bytes() == cue_bytes(expected)
    assert '.flac" WAVE\r\n' in destination.read_text(newline="")
    assert not list(tmp_path.rglob("*.wav"))
    assert "Saved CUE sheet" in window.profiles.notice.text()


def test_standalone_sheets_match_what_the_extraction_writes(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _window(qtbot, tmp_path)
    controller = window.controller
    mp3 = OutputPreset("mp3", "MP3", Mp3Settings(), folder="MP3")
    controller.settings.update(
        {"drive/extraction/mode": "burst", "encoding/keep_wave": True},
        outputs=(OutputPreset(), mp3),
    )
    controller._last_output_directory = tmp_path
    (tmp_path / "MP3").mkdir()
    proposed: list[Path] = []

    def choose(_parent: object, _title: str, path: str, _filter: str) -> tuple:
        proposed.append(Path(path))
        return str(tmp_path / f"standalone-{len(proposed)}.cue"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    controller.execute("cue_noncompliant")
    qtbot.waitUntil(
        lambda: (
            len(proposed) == 2
            and window.active_dialog is None
            and (tmp_path / "standalone-2.cue").exists()
        )
    )
    output = tmp_path / "output"
    output.mkdir()
    plan = controller._plan_output(
        output, cue=True, gap_policy=GapPolicy.PREVIOUS, compressed=True
    )
    # The first preset's sheet describes the folder of the kept WAV files;
    # the MP3 preset's is proposed in its own folder, beside its files.
    name = f"{controller.disc.title}.cue"
    assert proposed == [tmp_path / name, tmp_path / "MP3" / name]

    drive = controller.audio_drive
    assert drive is not None
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert set(result.cue_sheets) == {output / name, output / "MP3" / name}
    assert (tmp_path / "standalone-1.cue").read_bytes() == (output / name).read_bytes()
    assert (tmp_path / "standalone-2.cue").read_bytes() == (
        output / "MP3" / name
    ).read_bytes()


def test_standalone_sheet_without_presets_names_wav_files(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _window(qtbot, tmp_path)
    controller = window.controller
    controller.settings.update({}, outputs=(replace(OutputPreset(), enabled=False),))
    destination = tmp_path / "Chosen.cue"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "")
    )
    controller.execute("cue_corrected")
    qtbot.waitUntil(lambda: window.active_dialog is None and destination.exists())
    assert '.wav" WAVE\r\n' in destination.read_text(newline="")


@pytest.mark.parametrize("existing", [False, True])
def test_cue_save_as_cancellation_and_confirmed_replacement(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    window = _window(qtbot, tmp_path)
    destination = tmp_path / "Chosen.cue"
    if existing:
        destination.write_text("Old sheet")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: ("", ""))
    window.controller.execute("cue_current")
    assert window.active_dialog is None
    assert destination.exists() == existing
    if existing:
        assert destination.read_text() == "Old sheet"

    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "")
    )
    window.controller.execute("cue_current")
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert "TRACK 02 AUDIO" in destination.read_text()


@pytest.mark.parametrize("close_while_busy", [True, False])
def test_shutdown_after_cue_commit_never_prompts_for_next_sheet(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    close_while_busy: bool,
) -> None:
    from threading import Event

    from openaudiocopy.core.models.output import CueSheet
    from openaudiocopy.ui.workflows import cue_export

    window = _window(qtbot, tmp_path)
    window.show()
    plan = window.controller._plan_output(tmp_path, cue=True, cue_only=True)
    first = plan.output.cue_sheets[0]
    sheets = ((first, ()), (replace(first, filename="Second session.cue"), ()))
    destination = tmp_path / "First session.cue"
    prompts = []
    committed, release = Event(), Event()
    original_save = cue_export.save_cue

    def choose(*_args: object) -> tuple[str, str]:
        prompts.append(True)
        return str(destination), ""

    def save(
        sheet: CueSheet,
        path: Path,
        cancel: CancellationToken,
        *,
        overwrite: bool = False,
    ) -> Path:
        result = original_save(sheet, path, cancel, overwrite=overwrite)
        committed.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    monkeypatch.setattr(cue_export, "save_cue", save)
    window.controller._save_cues(sheets, tmp_path)
    dialog = window.active_dialog
    assert isinstance(dialog, cue_export.CueSaveDialog)
    try:
        qtbot.waitUntil(committed.is_set)
        if close_while_busy:
            window.close()
            assert window.closing
        else:
            # The continuation is already queued when this slot closes the app.
            dialog.accepted.connect(window.close)
        release.set()
        qtbot.waitUntil(lambda: not window.isVisible())
        qtbot.wait(20)
        assert prompts == [True]
        assert destination.read_bytes() == cue_bytes(first)
    finally:
        release.set()
