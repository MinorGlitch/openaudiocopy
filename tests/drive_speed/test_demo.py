"""Saved UI settings reach ordinary extraction and offline reference verifiers."""

import wave
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.drive_speed import ControlStatus, SpeedReason
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow


@pytest.mark.parametrize(
    ("scenario", "selection", "reduce", "succeeds"),
    [
        (Scenario.SPEED_RECOVERY, "actual", True, True),
        (Scenario.SPEED_RECOVERY, "actual", False, False),
        (Scenario.SPEED_RECOVERY, "4x", False, True),
        (Scenario.SPEED_RECURRING, "actual", True, True),
        (Scenario.SPEED_ROUNDED, "actual", True, True),
        (Scenario.SPEED_IGNORED, "4x", True, True),
        (Scenario.SPEED_UNSUPPORTED, "4x", True, True),
    ],
)
def test_virtual_ui_drive_control_and_verification(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Scenario,
    selection: str,
    reduce: bool,
    succeeds: bool,
) -> None:
    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Virtual speed-control scenario attempted a live request")

    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    settings_path = tmp_path / "current.cfg"
    settings = Preferences(settings_path)
    settings.update(
        {
            "drive/extraction/mode": "secure",
            "extraction/recovery_quality": "low",
            "drive/offset/speed": selection,
            "drive/offset/reduce_speed": reduce,
            "drive/read/spin_up": True,
            "general/show_status": False,
        }
    )
    window = MainWindow(
        settings=Preferences(settings_path), library_path=tmp_path / "library.sqlite3"
    )
    qtbot.addWidget(window)
    controller = window.controller
    controller.load_virtual("quick", scenario)
    workspace = controller.virtual_workspace
    assert workspace is not None
    window.model.check_all(True)
    destination = tmp_path / "output"
    destination.mkdir()
    dialog = controller.start_extraction(
        destination, operation=ExtractionOperation.TEST_COPY
    )
    assert dialog.plan.settings.speed.reduce_speed == reduce
    assert dialog.plan.settings.speed.spin_up
    dialog.start()
    try:
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=60000)
    finally:
        controller.engine.cancel()
        qtbot.waitUntil(lambda: not controller.engine.busy)

    result = dialog.job_result
    assert result is not None
    if not succeeds:
        assert result.phase == JobPhase.FAILED
        dialog.accept()
        return

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.drive_control.spin_up is not None
    assert result.drive_control.spin_up.reads <= 8
    assert all(
        t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
    )
    assert all(p.status == VerificationStatus.VERIFIED for p in result.ctdb)
    source = AlbumPcm(workspace.album.layout)
    for output in result.outputs:
        planned = next(
            f for f in dialog.plan.output.files if f.filename == output.path.name
        )
        expected = b"".join(
            source.read(
                SampleFramePosition(s.source.start), SampleFrameCount(s.source.frames)
            )
            for s in planned.spans
        )
        with wave.open(str(output.path), "rb") as audio:
            assert audio.readframes(audio.getnframes()) == expected

    changes = result.drive_control.changes
    if scenario in (
        Scenario.SPEED_RECOVERY,
        Scenario.SPEED_RECURRING,
        Scenario.SPEED_ROUNDED,
    ):
        if reduce:
            assert changes[-1].reason == SpeedReason.RESTORE
            assert changes[-1].requested_kbps is None
            assert changes[-1].reported_kbps == 8448
            assert any(c.reason == SpeedReason.RECOVERY for c in changes)
        else:
            assert changes[-1].reported_kbps == 704
    else:
        expected_status = ControlStatus.UNCHANGED
        if scenario == Scenario.SPEED_UNSUPPORTED:
            expected_status = ControlStatus.UNAVAILABLE
        assert changes[0].status == expected_status
    dialog.accept()
