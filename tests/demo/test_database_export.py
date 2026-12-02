"""DB Text exports from the virtual workspace, through the menu commands."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.metadata_export import (
    LibraryExportDialog,
    MetadataExportDialog,
)


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a real HTTP request")

    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    widget = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(widget)
    widget.show()
    widget.controller.load_virtual("quick")
    return widget


def save_as(monkeypatch: pytest.MonkeyPatch, destination: Path) -> None:
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_args: (str(destination), "DB text file (*.txt)"),
    )


def lines(path: Path) -> list[str]:
    data = path.read_bytes()
    assert data.startswith(b"\xff\xfe")
    text = data[2:].decode("utf-16-le")
    assert text.endswith("\r\n")
    return text.removesuffix("\r\n").split("\r\n")


def test_db_text_export_of_the_loaded_disc_uses_its_copy_crc_and_toc(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    controller.settings.update(
        {
            "drive/extraction/mode": "burst",
            "database/export_line": "%tracknr%;%trackcrc%;%cddbid%;%numtracks%",
        }
    )
    window.model.check_all(False)
    window.model.check_rows([0], True)
    output = tmp_path / "copy"
    output.mkdir()
    extraction = controller.start_extraction(output)
    extraction.start()
    qtbot.waitUntil(lambda: extraction.job_result is not None, timeout=30000)
    result = extraction.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED, result
    extraction.reject()
    copied = controller.disc.tracks[0].copy_crc
    assert copied

    destination = tmp_path / "CD information.txt"
    save_as(monkeypatch, destination)
    controller.execute("export_db_text")
    export = window.active_dialog
    assert isinstance(export, MetadataExportDialog)
    qtbot.waitUntil(lambda: export.button.text() == "Close")

    identifier = f"{cddb_id(drive.layout):08X}"
    count = len(controller.disc.tracks)
    assert export.message.text() == "CD information exported."
    assert lines(destination) == [
        f"01;{copied};{identifier};{count}",
        *(f"{n:02d};;{identifier};{count}" for n in range(2, count + 1)),
    ]
    export.reject()


def test_whole_database_export_writes_every_saved_disc(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = window.controller
    # Loading the virtual disc saved its record in the virtual library.
    assert controller.persistence.library_location().exists()
    controller.settings.update({"database/export_line": "%albumtitle%|%tracknr%"})

    destination = tmp_path / "CDInfo.txt"
    save_as(monkeypatch, destination)
    controller.execute("export_library_db_text")
    export = window.active_dialog
    assert isinstance(export, LibraryExportDialog)
    qtbot.waitUntil(lambda: export.button.text() == "Close")

    assert export.message.text() == "Exported 1 saved disc."
    exported = lines(destination)
    assert len(exported) == len(controller.disc.tracks)
    assert exported[0].endswith("|01")
    export.reject()


def test_an_invalid_saved_line_is_reported_before_choosing_a_file(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected(*_args: object) -> tuple[str, str]:
        pytest.fail("No file should be chosen for an invalid export line")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", unexpected)
    window.controller.settings.update({"database/export_line": "%nothing%"})

    for command in ("export_db_text", "export_library_db_text"):
        window.controller.execute(command)
        message = window.active_dialog
        assert isinstance(message, QMessageBox)
        assert "%nothing%" in message.text()
        message.reject()
