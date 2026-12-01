"""Continue album numbering through the ordinary offline workspace and output."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot
from support.outputs import image_drive

from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.models.tracks import Column
from openaudiocopy.ui.workspace_services import WorkspaceServices


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Numbering virtual discs attempted a real HTTP request")

    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    widget = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(widget)
    widget.show()
    return widget


def test_continue_numbering_disc_edits_sorting_and_restart(
    window: MainWindow, qtbot: QtBot, tmp_path: Path
) -> None:
    controller = window.controller
    assert not window.cover.continue_number.isEnabled()
    controller.load_virtual("quick")
    assert not window.cover.continue_number.isEnabled()
    window.cover.first_track.setValue(10)
    assert window.model.data(window.model.index(0, Column.TRACK)) == "10"

    window.model.sort(Column.TRACK, Qt.SortOrder.DescendingOrder)
    window.model.check_all(False)
    window.model.check_rows([0], True)
    controller.load_virtual("night")
    assert window.cover.continue_number.isEnabled()
    window.cover.continue_number.click()
    window.cover.continue_number.click()
    assert controller.disc.first_track == 16
    assert window.model.data(window.model.index(0, Column.TRACK)) == "16"
    assert window.model.data(window.model.index(5, Column.TRACK)) == "21"
    assert [track.number for track in controller.disc.tracks] == list(range(1, 7))

    window.close()
    qtbot.waitUntil(lambda: controller.workspaces.closed)
    restarted = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(restarted)
    restarted.controller.load_virtual("quick")
    restarted.cover.continue_number.click()
    assert restarted.controller.disc.first_track == 22


def test_normal_and_virtual_numbering_are_isolated(window: MainWindow) -> None:
    controller = window.controller
    controller.load_drive(image_drive())
    window.cover.first_track.setValue(30)
    normal = controller.workspaces.current.numbering
    assert normal.last == 31
    controller.load_virtual("quick")
    assert not window.cover.continue_number.isEnabled()
    window.cover.first_track.setValue(10)
    controller.load_virtual("night")
    window.cover.continue_number.click()
    assert controller.disc.first_track == 16
    assert normal.last == 31

    controller.clear_disc()
    assert not window.cover.continue_number.isEnabled()
    assert controller.workspaces.current.numbering is normal
    assert normal.last == 31


def test_busy_workspace_cannot_continue_numbering(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = window.controller
    controller.load_virtual("quick")
    controller.load_virtual("night")
    assert window.cover.continue_number.isEnabled()
    with monkeypatch.context() as patch:
        patch.setattr(WorkspaceServices, "busy", property(lambda _self: True))
        controller.workspaces.changed.emit()
        assert not window.cover.continue_number.isEnabled()
        controller.continue_track_numbering()
        assert controller.disc.first_track == 1

    controller.workspaces.changed.emit()
    assert window.cover.continue_number.isEnabled()


def test_continued_numbers_reach_flac_without_changing_verification(
    window: MainWindow, qtbot: QtBot, tmp_path: Path
) -> None:
    controller = window.controller
    controller.load_virtual("quick")
    window.cover.first_track.setValue(10)
    controller.load_virtual("night")
    window.cover.continue_number.click()
    window.model.check_all(False)
    window.model.check_rows([0], True)
    controller.settings.update({"drive/extraction/mode": "burst"})
    output = tmp_path / "output"
    output.mkdir()
    dialog = controller.start_extraction(
        output,
        compressed=True,
        operation=ExtractionOperation.TEST_COPY,
    )
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=30000)
    result = dialog.job_result
    assert result is not None
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].number == 1
    assert result.tracks[0].comparison == PassComparison.MATCH
    assert result.tracks[0].accuraterip.status == VerificationStatus.VERIFIED
    encoded = [item for item in result.outputs if item.path.suffix == ".flac"]
    assert len(encoded) == 1
    assert encoded[0].path.name.startswith("16 - ")
    assert encoded[0].track_numbers == (1,)
    assert ("TRACKNUMBER", "16") in read_metadata(encoded[0].path).tags
    dialog.reject()
