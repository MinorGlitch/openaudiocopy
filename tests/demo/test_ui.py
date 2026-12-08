"""Exercise the same Qt actions used when a real disc is inserted."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.virtual_disc import load_virtual

from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.external.gd3 import provider as gd3_provider
from openaudiocopy.external.gd3.soap import GD3Credentials
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.library.repository import Library
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.drive_offset import DriveOffsetDialog
from openaudiocopy.ui.workflows.metadata import MetadataDialog


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a real HTTP request")

    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    widget = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(widget)
    widget.show()
    load_virtual(widget.controller, "quick")
    return widget


def test_metadata_candidates_artwork_library_and_eject(
    window: MainWindow,
    qtbot: QtBot,
) -> None:
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    assert window.cover.data
    assert controller.persistence.library_location() == workspace.library_path
    controller.select_metadata_provider("musicbrainz")
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: len(dialog.candidates) == 2, timeout=5000)
    assert dialog.candidates[0].details.country != dialog.candidates[1].details.country
    dialog.reject()
    assert Library(workspace.library_path).find_by_toc(workspace.drive.layout.toc_hash)

    controller.clear_disc()
    # Clearing waits for workspace work, like loading.
    qtbot.waitUntil(lambda: controller.virtual_workspace is None)
    assert controller.persistence.library_location() != workspace.library_path
    assert controller.resources is controller._normal_resources
    assert controller.accuraterip.resources is controller.resources


def test_gd3_options_work_in_the_virtual_workspace_without_a_sign_in(
    window: MainWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bodies: list[bytes] = []
    build = gd3_provider.request_body

    def record_body(
        operation: str,
        parameters: tuple[tuple[str, str], ...],
        credentials: GD3Credentials,
        request_id: int,
        *,
        eac_subscription: bool = False,
    ) -> bytes:
        body = build(
            operation,
            parameters,
            credentials,
            request_id,
            eac_subscription=eac_subscription,
        )
        bodies.append(body)
        return body

    monkeypatch.setattr(gd3_provider, "request_body", record_body)
    controller = window.controller
    controller.settings.update(
        {
            "metadata/gd3/username": "real-user",
            "metadata/gd3/password": "real-secret",
            "metadata/gd3/eac_subscription": True,
        }
    )
    controller.select_metadata_provider("gd3")
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: len(dialog.candidates) == 2, timeout=5000)

    # The closed demo answers its own account; the saved one is never sent.
    assert bodies
    for body in bodies:
        assert b"EACCDRipper" in body
        assert b"real-user" not in body
        assert b"real-secret" not in body
    dialog.reject()


def test_drive_offset_lookup_is_available_and_persists(
    window: MainWindow,
    qtbot: QtBot,
) -> None:
    window.controller.show_drive_offset()
    dialog = window.active_dialog
    assert isinstance(dialog, DriveOffsetDialog)
    dialog.lookup_button.click()
    qtbot.waitUntil(lambda: dialog.record is not None and dialog.record.frames == 0)
    dialog.save()
    drive = window.controller.audio_drive
    assert isinstance(drive, HardwareDrive)
    saved = window.controller.drive_offsets.load(drive.identity)
    assert saved is not None and saved.frames == 0
    load_virtual(window.controller, "night")
    assert window.controller.drive_offsets.load(drive.identity) == saved


def test_test_copy_and_flac_use_real_engine_and_log(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    controller = window.controller
    window.model.check_all(False)
    window.model.check_rows([0], True)
    controller.settings.update({"drive/extraction/mode": "burst"})
    dialog = controller.start_extraction(
        tmp_path,
        compressed=True,
        operation=ExtractionOperation.TEST_COPY,
    )
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=30000)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED, result
    assert result.tracks[0].comparison == PassComparison.MATCH
    assert result.tracks[0].accuraterip.status == VerificationStatus.VERIFIED
    assert list(tmp_path.rglob("*.flac"))
    assert result.log_path is not None
    text = read_report(result.log_path)
    assert "Test CRC" in text and "Copy CRC" in text and "Virtual CD drive" in text
    assert "Exact Audio Copy V" not in text


def test_faulted_disc_is_reinserted_and_normal_settings_restored(
    window: MainWindow, qtbot: QtBot
) -> None:
    controller = window.controller
    load_virtual(controller, "quick", Scenario.MEDIA_CHANGE)
    first = controller.audio_drive
    load_virtual(controller, "quick", Scenario.CLEAN)
    assert controller.audio_drive is not first
    controller.clear_disc()
    qtbot.waitUntil(lambda: controller.virtual_workspace is None)
    assert controller.drive_offsets is controller._normal_offsets
    assert controller.drive_capabilities is controller._normal_capabilities


def test_image_command_discovers_gaps_before_opening_extraction(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtWidgets import QFileDialog

    from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog
    from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog

    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *_args: str(tmp_path)
    )
    window.controller.execute("image_wav")
    assert isinstance(window.active_dialog, LayoutDiscoveryDialog)
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, EngineExtractionDialog))
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    assert dialog.plan.layout.gaps_known
    assert dialog.plan.create_cue
    dialog.reject()
