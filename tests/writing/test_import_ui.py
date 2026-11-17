"""Exercise file import, code choices and CUE encoding through the authoring UI."""

import json
import subprocess
from pathlib import Path

import pytest
from openaudiocopy_flac import executable
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFileDialog
from pytestqt.qtbot import QtBot

from openaudiocopy.application.writing.project import open_cue
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.application.writing.storage import load_project
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.ui.writing.track import TrackDialog
from openaudiocopy.ui.writing.window import WritingWindow

from .test_preparation import wave_file


def tagged_flac(root: Path, barcode: str, isrc: str) -> Path:
    source = root / "audio.wav"
    wave_file(source, 300 * 588)
    destination = root / "audio.flac"
    subprocess.run(
        [
            str(executable()),
            "--silent",
            "--tag=TITLE=Audio",
            f"--tag=BARCODE={barcode}",
            f"--tag=ISRC={isrc}",
            "-o",
            str(destination),
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    return destination


def writer(qtbot: QtBot, root: Path) -> tuple[WritingWindow, VirtualWriter]:
    backend = VirtualWriter(root / "recorder")
    service = WritingService(backend, root / "jobs", backend.load, backend.reserve)
    window = WritingWindow(service)
    qtbot.addWidget(window)
    window.show()
    window._media(backend.media)
    return window, backend


def add_file(
    window: WritingWindow, path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: ([str(path)], ""))
    window.add.click()
    qtbot.waitUntil(lambda: not window.busy)
    assert window.opened is not None, window.status.text()
    assert window.table.rowCount() == 1


@pytest.mark.parametrize("codes", [True, False])
@pytest.mark.parametrize(
    "barcode,isrc",
    [
        ("036000291452", ""),
        ("", "US-ABC-24-00123"),
        ("036000291452", "US-ABC-24-00123"),
    ],
)
def test_audio_import_resolves_codes_before_writing(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    codes: bool,
    barcode: str,
    isrc: str,
) -> None:
    source = tagged_flac(tmp_path, barcode, isrc)
    original = source.read_bytes()
    window, _ = writer(qtbot, tmp_path)
    window.codes.setChecked(codes)
    add_file(window, source, qtbot, monkeypatch)

    assert window.opened is not None
    assert window.catalog.text() == ("0036000291452" if barcode else "")
    assert window.opened.project.tracks[0].isrc == ("USABC2400123" if isrc else "")
    window.write.click()
    qtbot.waitUntil(lambda: window.last_result is not None, timeout=15000)
    assert window.last_result is not None
    assert window.last_result.written, window.last_result.error
    assert window.last_result.verification_status == "Matched"
    assert source.read_bytes() == original


def test_unresolved_codes_remain_editable_and_can_be_excluded(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tagged_flac(tmp_path, "not an MCN", "not an ISRC")
    original = source.read_bytes()
    window, backend = writer(qtbot, tmp_path)
    add_file(window, source, qtbot, monkeypatch)
    window.write.click()
    assert not window.busy and window.last_result is None and backend.media.blank
    assert "MCN" in window.status.text() and "Track 01" in window.status.text()

    saved = tmp_path / "editable.oacdisc"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(saved), ""))
    window.save.click()
    qtbot.waitUntil(lambda: not window.busy)
    restored = load_project(saved, CancellationToken())
    assert restored.project.catalog == "not an MCN"
    assert restored.project.tracks[0].isrc == "not an ISRC"

    def edit_track() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, TrackDialog)
        assert dialog.isrc.text() == "not an ISRC"
        dialog.title.setText("Edited track")
        dialog.accept()

    window.table.selectRow(0)
    QTimer.singleShot(0, edit_track)
    window.properties.click()
    title = window.table.item(0, 1)
    assert title is not None and title.text() == "Edited track"
    window.codes.setChecked(False)
    window.write.click()
    qtbot.waitUntil(lambda: window.last_result is not None, timeout=15000)
    result = window.last_result
    assert result is not None and result.written, window.status.text()
    assert result.verification_status == "Matched"
    assert result.report is not None
    report = json.loads(result.report.read_text())
    assert report["options"]["codes"] is False
    assert report["project"]["catalog"] == "not an MCN"
    assert report["project"]["tracks"][0]["isrc"] == "not an ISRC"
    assert source.read_bytes() == original


def test_cue_encoding_choice_retries_without_replacing_current_project(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "Café.wav"
    wave_file(source, 300 * 588)
    cue = tmp_path / "legacy.cue"
    cue.write_bytes(
        'TITLE "Café"\nFILE "Café.wav" WAVE\nTRACK 01 AUDIO\n'
        'TITLE "Crème"\nINDEX 01 00:00:00\n'.encode("cp1252")
    )
    window, _ = writer(qtbot, tmp_path)
    add_file(window, source, qtbot, monkeypatch)
    previous = window.opened
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(cue), ""))
    window.open_button.click()
    qtbot.waitUntil(lambda: not window.busy)
    assert "encoding" in window.status.text()
    assert window.opened is previous

    window.cue_encoding.setCurrentIndex(window.cue_encoding.findData("cp1252"))
    window.open_button.click()
    qtbot.waitUntil(lambda: not window.busy)
    assert window.opened is not None
    assert (
        window.opened.project
        == open_cue(cue, CancellationToken(), encoding="cp1252").project
    )
    assert window.title.text() == "Café"
    title = window.table.item(0, 1)
    assert title is not None and title.text() == "Crème"
    window.write.click()
    qtbot.waitUntil(lambda: window.last_result is not None, timeout=15000)
    result = window.last_result
    assert result is not None and result.written, window.status.text()
    assert result.verification_status == "Matched"
