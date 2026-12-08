"""Print Disc Label in the main window, run in the virtual workspace."""

from pathlib import Path

import pytest
from PySide6.QtGui import QImage
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import QDialog, QFileDialog
from pytestqt.qtbot import QtBot

from openaudiocopy.core.labels.saved import Alignment, used_labels
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.labels.window import AlignmentDialog, DiscLabelWindow
from openaudiocopy.ui.main_window import MainWindow


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    widget = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(widget)
    widget.controller.load_virtual("quick")
    return widget


def label_window(window: MainWindow, qtbot: QtBot) -> DiscLabelWindow:
    action = window.menus.actions["print_disc_label"]
    assert action.text() == "Print Disc &Label..."
    action.trigger()
    dialog = next(
        item for item in window.document_windows if isinstance(item, DiscLabelWindow)
    )
    qtbot.waitUntil(lambda: not dialog.busy)
    return dialog


def choose(dialog: DiscLabelWindow, caption: str) -> None:
    for row in range(dialog.images.count()):
        if dialog.images.item(row).text() == caption:
            dialog.images.setCurrentRow(row)
            return
    raise AssertionError(caption)


def test_the_album_cover_and_the_archives_disc_picture_are_offered(
    window: MainWindow, qtbot: QtBot
) -> None:
    dialog = label_window(window, qtbot)

    captions = [dialog.images.item(row).text() for row in range(dialog.images.count())]
    assert captions == ["Front cover", "Disc (online)"]
    assert dialog.design.source is None
    assert "Open Horizons" in dialog.text.text()

    # A picture of the disc is laid out round the disc found in it.
    choose(dialog, "Disc (online)")
    assert dialog.design.source is not None
    assert dialog.design.source.radius == pytest.approx(260 / 600, abs=0.02)
    assert "disc was found" in dialog.status.text()

    # Searching again finds the same picture and does not offer it twice.
    dialog.search.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.images.count() == 2


def pdf_printer(path: Path) -> QPrinter:
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(path))
    return printer


def test_a_label_sheet_prints_on_its_next_free_label(
    window: MainWindow, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = label_window(window, qtbot)
    printed = tmp_path / "sheet.pdf"
    monkeypatch.setattr(dialog, "_new_printer", lambda: pdf_printer(printed))
    monkeypatch.setattr(QPrintDialog, "exec", lambda _self: QDialog.DialogCode.Accepted)
    # Print is enabled only with a printer to print on; CI machines have none.
    dialog.printer.addItem("Test printer")
    dialog.target.setCurrentIndex(dialog.target.findData("herma-4460"))
    # The sheet's own labels: Ø 116 mm round an 18.5 mm hole.
    assert (dialog.design.media.outer, dialog.design.media.inner) == (116.0, 18.5)
    assert dialog.slot == 0

    dialog.print.click()

    assert printed.stat().st_size > 1000
    saved = str(window.controller.settings.get("labels/used"))
    assert used_labels(saved, "herma-4460") == {0}
    assert dialog.slot == 1
    assert window.controller.settings.get("labels/target") == "herma-4460"

    dialog.new_sheet.click()
    used = str(window.controller.settings.get("labels/used"))
    assert not used_labels(used, "herma-4460")


def test_export_saves_the_disc_at_print_resolution_with_its_hole_clear(
    window: MainWindow, qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = label_window(window, qtbot)
    path = tmp_path / "label.png"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args, **_kw: (str(path), "")
    )

    dialog.export.click()

    image = QImage(str(path))
    assert image.width() == image.height() == 2835
    middle = image.width() // 2
    assert image.pixelColor(middle, middle).alpha() == 0
    assert image.pixelColor(5, 5).alpha() == 0
    # Halfway out along the radius lies the printed image.
    assert image.pixelColor(middle, middle // 2).alpha() == 255


def test_alignment_moves_the_print_against_the_measured_error(qtbot: QtBot) -> None:
    dialog = AlignmentDialog(Alignment())
    qtbot.addWidget(dialog)
    dialog.right.setValue(1.5)
    dialog.down.setValue(-0.5)

    assert dialog.value() == Alignment(-1.5, 0.5)
    again = AlignmentDialog(dialog.value())
    qtbot.addWidget(again)
    assert again.right.value() == 1.5 and again.down.value() == -0.5
