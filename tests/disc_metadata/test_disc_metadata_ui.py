"""The CD-Text action shares native review and respects drive handoff and closing."""

from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.library.repository import Library
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.metadata import MetadataDialog


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("CD-Text must not use HTTP")

    monkeypatch.setattr(HttpxTransport, "send", forbidden)
    widget = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(widget)
    widget.controller.load_virtual("quick", Scenario.MULTILINGUAL_CD_TEXT)
    return widget


def test_action_selects_language_and_reviews_codes_before_saving(
    window: MainWindow, qtbot: QtBot, tmp_path: Path
) -> None:
    controller = window.controller
    selected_provider = controller.settings.get("metadata/provider/name")
    controller.execute("get_cdtext")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert len(dialog.candidates) == 2
    assert dialog.selected_candidate is None
    assert dialog.releases.isColumnHidden(2)
    assert dialog.find_covers.isHidden() and dialog.picture.isHidden()
    french = next(
        i for i, c in enumerate(dialog.candidates) if c.description.startswith("French")
    )
    row = next(
        i
        for i in range(dialog.releases.rowCount())
        if (item := dialog.releases.item(i, 0)) is not None
        and item.data(Qt.ItemDataRole.UserRole) == french
    )
    dialog.releases.selectRow(row)
    assert any(c.field == "tag:ISRC" for c in dialog.review.rows)
    assert any(c.field == "upc" for c in dialog.review.rows)
    dialog.review.select_all()
    dialog.apply()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert controller.disc.title == "Horizons ouverts"
    assert controller.disc.tracks[0].title == "Lumière du matin"
    assert controller.disc.upc == "5901234123457"
    assert ("ISRC", "GBABC2600001") in controller.disc.tracks[0].tags
    assert controller.settings.get("metadata/provider/name") == selected_provider
    drive = controller.audio_drive
    assert isinstance(drive, HardwareDrive)
    library = Library(controller.persistence.library_location())
    assert any(
        r.metadata.title == "Horizons ouverts"
        for r in library.find_by_toc(drive.layout.toc_hash)
    )
    controller.audio_drive = drive.with_layout(
        discover_drive_layout(drive, CancellationToken()).layout
    )
    controller.settings.update({"tools/cue_cd_text": False, "tools/cue_codes": True})
    plan = controller._plan_output(tmp_path, cue=True)
    assert not plan.cue_metadata.include_text and plan.cue_metadata.read_codes
    assert ("BARCODE", "5901234123457") in plan.tags.values
    assert plan.tracks[0].tags[-1] == ("ISRC", "GBABC2600001")


def test_reading_waits_for_playback_handoff_and_shutdown_cancels_pending_open(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    callbacks: list[Callable[[], None]] = []

    def handoff(callback: Callable[[], None]) -> bool:
        callbacks.append(callback)
        return True

    monkeypatch.setattr(window.controller.playback, "handoff", handoff)
    window.controller.execute("get_cdtext")
    assert window.active_dialog is None and len(callbacks) == 1
    window._close_pending = True
    callbacks[0]()
    assert window.active_dialog is None
