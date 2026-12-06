"""EAC's CD Information in the CD Layout Editor: Various artists and the UPC check."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox, QWidget
from pytestqt.qtbot import QtBot
from support.writing import wave_file, writer

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.ui.writing.dialogs import (
    UPC_LENGTH_WRONG,
    VARIOUS_ARTISTS,
    DiscInformationDialog,
)


@pytest.fixture
def dialog(qtbot: QtBot) -> Iterator[DiscInformationDialog]:
    parent = QWidget()
    qtbot.addWidget(parent)
    yield DiscInformationDialog(parent)
    parent.close()


def test_various_artists_is_the_cd_artist_various_artists(
    qtbot: QtBot, dialog: DiscInformationDialog
) -> None:
    # An artist that starts with "various" opens ticked, as in EAC.
    dialog.performer.setText("various people")
    dialog.show()
    assert dialog.various.isChecked()
    assert dialog.performer.text() == VARIOUS_ARTISTS
    assert not dialog.performer.isEnabled()
    dialog.hide()

    dialog.performer.setText("The Band")
    dialog.show()
    assert not dialog.various.isChecked() and dialog.performer.isEnabled()
    dialog.various.setChecked(True)
    assert dialog.performer.text() == VARIOUS_ARTISTS
    assert not dialog.performer.isEnabled()
    # Unticking brings back what was typed.
    dialog.various.setChecked(False)
    assert dialog.performer.text() == "The Band" and dialog.performer.isEnabled()


def test_a_typed_various_artist_is_saved_as_various_artists(
    dialog: DiscInformationDialog,
) -> None:
    dialog.show()
    dialog.performer.setText("VARIOUS")
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.performer.text() == VARIOUS_ARTISTS


@pytest.mark.parametrize(
    ("upc", "accepted"),
    [
        ("", True),
        ("0075678578823", True),
        # OAC also takes a 12-digit UPC-A.
        ("075678578823", True),
        ("12345", False),
        ("07567857882x", False),
    ],
)
def test_the_upc_must_have_13_characters(
    dialog: DiscInformationDialog,
    monkeypatch: pytest.MonkeyPatch,
    upc: str,
    accepted: bool,
) -> None:
    shown: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "warning", lambda _parent, _title, text: shown.append(text)
    )
    dialog.show()
    dialog.catalog.setText(upc)
    dialog.accept()
    assert (dialog.result() == QDialog.DialogCode.Accepted) == accepted
    assert shown == ([] if accepted else [UPC_LENGTH_WRONG])


def test_the_layout_takes_the_cd_artist_various_artists(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "audio.wav"
    wave_file(source, 5 * 44100)
    window, _ = writer(qtbot, tmp_path)
    window.set_project(open_files((source,), CancellationToken()))

    def exec_(self: DiscInformationDialog) -> int:
        self.show()
        self.various.setChecked(True)
        self.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(DiscInformationDialog, "exec", exec_)
    window.disc_properties.click()
    assert window.opened is not None
    assert window.opened.project.performer == VARIOUS_ARTISTS
