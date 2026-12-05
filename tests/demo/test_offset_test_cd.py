"""The virtual EAC Offset CD lets read-offset detection run without hardware."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.application.writing.calibration import (
    is_offset_test_disc,
    read_offset_test,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.core.writing.offset_test_disc import DISC_ID, MarkerSearch
from openaudiocopy.demo.catalog import OFFSET_TEST, Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.offsets.model import OffsetOrigin
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.drive_offset import DriveOffsetDialog
from openaudiocopy.ui.workflows.virtual_disc import VirtualDiscDialog


def test_the_virtual_disc_is_eacs_offset_test_cd(tmp_path: Path) -> None:
    workspace = open_workspace(tmp_path, album_by_key("offset"), Scenario.CLEAN)
    layout = workspace.drive.layout

    assert cddb_id(layout) == DISC_ID
    assert is_offset_test_disc(layout)
    assert workspace.load_record() is None
    with pytest.raises(ValueError, match="test CD"):
        _ = workspace.record

    # Written 30 samples late, read by a drive with no read offset.
    found = read_offset_test(workspace.drive, CancellationToken())
    assert found == MarkerSearch(offset=30, confirmed=True)


def test_the_disc_chooser_lists_the_offset_test_cd(qtbot: QtBot) -> None:
    dialog = VirtualDiscDialog()
    qtbot.addWidget(dialog)
    keys = [dialog.album.itemData(index) for index in range(dialog.album.count())]
    assert OFFSET_TEST.key in keys


def test_drive_options_measures_the_offset_test_cd(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    window.controller.load_virtual("offset")

    window.controller.show_drive_offset()
    dialog = window.active_dialog
    assert isinstance(dialog, DriveOffsetDialog)
    assert dialog.calibrate_button.text() == "Measure with offset test CD"
    dialog.calibrate_button.click()
    qtbot.waitUntil(
        lambda: dialog.record is not None and dialog.record.frames == 30,
        timeout=10000,
    )

    assert dialog.record is not None
    assert dialog.record.origin == OffsetOrigin.TEST_CD
    assert "Found CD: EAC Offset CD. Sample offset: +30" in dialog.status.text()


def test_the_offset_test_cd_loads_named_and_starts_no_lookup(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    # An unknown CD would open the lookup, which for GD3 asks to sign in.
    controller.settings.update(
        {
            "general/handle_unknown_cd": True,
            "general/unknown_cd_action": "lookup",
            "metadata/provider/name": "gd3",
        }
    )

    controller.load_virtual("offset")
    qtbot.wait(500)

    assert controller.disc.title == "EAC Offset CD"
    assert [track.title for track in controller.disc.tracks] == ["Offset test"]
    assert "Detect read sample offset correction" in window.profiles.notice.text()
    assert window.active_dialog is None
