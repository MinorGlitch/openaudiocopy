"""Saved UI settings reach ordinary extraction and offline reference verifiers."""

import wave
from functools import partial
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.drive_speed import FastForwardClock

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.drive_speed import (
    ControlStatus,
    DriveControlReport,
    SpeedChange,
    SpeedReason,
)
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import RecoveryStatus
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.devices.hardware.detection.model import DriveRecord
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.drive_options import drive_sheet
from openaudiocopy.ui.main_window import MainWindow

# Reductions and accelerations requested while Test and Copy read the album.
#
# Sector 390 of the first track fails above 8x (1408), in the 20-sector block
# that starts at 380. The drive starts in automatic mode at 48x.
# A reduction takes the highest confirmed rate at most half the current one.
# The first acceleration after a troubled block needs the clean interval that
# applied before it. A block's first reduction adds 70 sectors to the next
# ones, once: its sectors, read one at a time when its own read fails, share
# that addition.
SPEED_CHANGES = {
    # The drive has 1x, 2x, 4x, 6x, 8x, 12x, 16x, 24x, 32x, 40x and 48x.
    # Test: the block fails at the automatic rate and the sector at 4224. Its
    # round at 2112 fails; the second reads it at 1056. The interval is 170
    # sectors, and every 170 sectors the rate rises: to 1408, 2112, 2816 and
    # 4224.
    # Copy: met at 4224, the block fails there and the sector at 2112; its
    # first round reads it at 1056. The interval is now 240 sectors, and every
    # 240 sectors the rate rises, up to the automatic mode.
    Scenario.SPEED_RECOVERY: (
        [4224, 2112, 1056, 2112, 1056],
        [1408, 2112, 2816, 4224, 1408, 2112, 2816, 4224, 5632, 7040, None],
    ),
    # The drive rounds down to 1x, 2x, 4x, 8x, 16x, 24x, 32x and 48x.
    # Test: the block fails at the automatic rate and the sector at 4224; its
    # first round reads it at 1408. Every 170 sectors the rate rises: to 2816,
    # 4224, 5632 and the automatic mode.
    # Copy: the same reductions from the automatic rate, then a rise every 240
    # sectors.
    Scenario.SPEED_ROUNDED: (
        [4224, 1408, 4224, 1408],
        [2816, 4224, 5632, None, 2816, 4224, 5632, None],
    ),
}


# The saved speed selection for the drive's automatic mode.
AUTOMATIC = 0


def requested(
    changes: tuple[SpeedChange, ...], reason: SpeedReason
) -> list[int | None]:
    return [change.requested_kbps for change in changes if change.reason == reason]


def assert_changes_follow_the_rules(control: DriveControlReport) -> None:
    """Reductions at least halve the rate; accelerations take one step."""
    rates = control.available_rates
    current = None

    for change in control.changes:
        if change.reason == SpeedReason.RECOVERY:
            assert current is not None
            assert change.reported_kbps == max(
                rate for rate in rates if 2 * rate <= current
            )
        if change.reason == SpeedReason.ACCELERATION:
            assert current is not None
            assert change.reported_kbps == min(rate for rate in rates if rate > current)
        current = change.reported_kbps


@pytest.mark.parametrize(
    ("scenario", "selection", "reduce", "recovered"),
    [
        (Scenario.SPEED_RECOVERY, AUTOMATIC, True, True),
        (Scenario.SPEED_RECOVERY, AUTOMATIC, False, False),
        (Scenario.SPEED_RECOVERY, 704, False, True),
        (Scenario.SPEED_RECURRING, AUTOMATIC, True, True),
        (Scenario.SPEED_ROUNDED, AUTOMATIC, True, True),
        (Scenario.SPEED_IGNORED, 704, True, True),
        (Scenario.SPEED_UNSUPPORTED, 704, True, True),
    ],
)
def test_virtual_ui_drive_control_and_verification(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Scenario,
    selection: int,
    reduce: bool,
    recovered: bool,
) -> None:
    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Virtual speed-control scenario attempted a live request")

    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    # Spin-up pauses between its reads; skip those pauses, not the reads.
    monkeypatch.setattr(
        "openaudiocopy.application.extraction_tasks.service.ExtractionJob",
        partial(ExtractionJob, read_clock=FastForwardClock()),
    )
    settings_path = tmp_path / "current.cfg"
    settings = Preferences(settings_path)
    settings.update(
        {
            "drive/extraction/mode": "secure",
            # Halving from 48x takes up to three rounds to reach the 8x that
            # the fault needs; Low quality allows one.
            "extraction/recovery_quality": "medium",
            "drive/offset/speed_kbps": selection,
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
    assert result.phase == JobPhase.COMPLETED, result.failure
    if not recovered:
        # At an unchanged rate the damaged block is delivered as it stands.
        damaged, *others = result.tracks
        assert all(
            read.recovery.status == RecoveryStatus.SUSPICIOUS for read in damaged.passes
        )
        assert damaged.accuraterip.status != VerificationStatus.VERIFIED
        assert all(t.accuraterip.status == VerificationStatus.VERIFIED for t in others)
        return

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
            assert_changes_follow_the_rules(result.drive_control)
            if scenario in SPEED_CHANGES:
                reductions, accelerations = SPEED_CHANGES[scenario]
                assert requested(changes, SpeedReason.RECOVERY) == reductions
                assert requested(changes, SpeedReason.ACCELERATION) == accelerations
        else:
            assert changes[-1].reported_kbps == 704
    else:
        expected_status = ControlStatus.UNCHANGED
        if scenario == Scenario.SPEED_UNSUPPORTED:
            expected_status = ControlStatus.UNAVAILABLE
        assert changes[0].status == expected_status


@pytest.mark.parametrize(
    ("scenario", "multiples"),
    [
        (Scenario.CACHED, (1, 2, 4, 6, 8, 12, 16, 24, 32, 40, 48)),
        (Scenario.SPEED_ROUNDED, (1, 2, 4, 8, 16, 24, 32, 48)),
        # It stays at the 24x it starts with, whatever is asked for.
        (Scenario.SPEED_IGNORED, (24,)),
    ],
)
def test_feature_detection_finds_the_virtual_drives_speeds_for_speed_selection(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Scenario,
    multiples: tuple[int, ...],
) -> None:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    controller = window.controller
    controller.load_virtual("quick", scenario)
    drive = controller.audio_drive
    assert isinstance(drive, HardwareDrive)
    assert drive_sheet(controller).selectable_speeds is None

    token = CancellationToken()
    now = 0.0

    def elapsed(seconds: float) -> None:
        nonlocal now
        now += seconds

    monkeypatch.setattr(token, "wait", elapsed)
    result = detect(drive, token, clock=lambda: now)
    controller.drive_capabilities.save(DriveRecord(result))

    rates = tuple(176 * multiple for multiple in multiples)
    assert result.selectable_speeds is not None
    assert result.selectable_speeds.rates == rates
    assert not result.selectable_speeds.detail
    assert drive_sheet(controller).selectable_speeds == rates
