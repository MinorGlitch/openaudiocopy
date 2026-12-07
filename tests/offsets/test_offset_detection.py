"""EAC's Detect read sample offset correction, in Drive Options."""

import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox, QPushButton, QSpinBox
from pytestqt.qtbot import QtBot
from support.accuraterip_service import offset_bytes, provider
from support.http import ScriptedTransport
from support.scripted_drive import CachedBackend

from openaudiocopy.application.offsets import (
    OffsetDetection,
    detect_read_offset,
    lookup_offset,
)
from openaudiocopy.application.writing.burn_reports import (
    burned_with,
    offset_test_burns,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.detection.run import EdgeReads
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.drive_offset import DriveOffsetDialog
from openaudiocopy.ui.workflows.offset_detection import OffsetDetectionDialog


def typed_zero(identity: HardwareIdentity) -> DriveOffset:
    """A typed read offset of 0 beside AccurateRip's +6."""
    return DriveOffset(
        identity,
        0,
        OffsetOrigin.MANUAL,
        published_frames=6,
        published_sha256="0" * 64,
        published_confirmations=255,
    )


def test_overread_reads_as_eac_shows_it() -> None:
    assert EdgeReads(lead_in=True, lead_out=True).text == "Lead In & Lead Out"
    assert EdgeReads(lead_in=True, lead_out=False).text == "Only Lead In"
    assert EdgeReads(lead_in=False, lead_out=True).text == "Only Lead Out"
    assert EdgeReads(lead_in=False, lead_out=False).text == "None"
    # Apply ticks Overread only for the edge the offset moves toward.
    assert EdgeReads(lead_in=False, lead_out=True).covers(47)
    assert not EdgeReads(lead_in=False, lead_out=True).covers(-47)
    assert not EdgeReads(lead_in=True, lead_out=True).covers(0)


def test_a_lookup_says_the_drive_s_own_correction_is_kept(tmp_path: Path) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert drive.identity is not None
    record = DriveOffset(drive.identity, 12, OffsetOrigin.MANUAL)
    service = provider(
        tmp_path,
        ScriptedTransport(Response(200, offset_bytes(6, drive.identity.model))),
    )

    update = lookup_offset(record, service, CancellationToken(), FetchMode.ONLINE)

    assert update.record.frames == 12 and update.record.published_frames == 6
    assert update.detail == (
        "AccurateRip publishes +6 samples for this drive model, which differs from "
        "this drive's manual correction of +12 samples. That correction is kept."
    )


def detect(
    qtbot: QtBot, tmp_path: Path, album: str, scenario: Scenario
) -> tuple[MainWindow, SettingsDialog, OffsetDetectionDialog]:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    window.controller.load_virtual(album, scenario)
    window.controller.execute("settings_drive")
    sheet = window.active_dialog
    assert isinstance(sheet, SettingsDialog)
    button = sheet.pages["Offset / Speed"].findChild(QPushButton, "detect_offset")
    assert button is not None and button.text() == (
        "Detect read sample offset correction..."
    )
    button.click()
    analyzing = window.active_dialog
    assert isinstance(analyzing, OffsetDetectionDialog)
    assert analyzing.windowTitle() == "Detect Read Sample Offset"
    qtbot.waitUntil(lambda: not analyzing.busy, timeout=30000)
    return window, sheet, analyzing


def controls(sheet: SettingsDialog) -> tuple[QSpinBox, QCheckBox]:
    page = sheet.pages["Offset / Speed"]
    read, overread = page.controls["read_samples"], page.controls["overread"]
    assert isinstance(read, QSpinBox) and isinstance(overread, QCheckBox)
    return read, overread


def test_the_offset_test_cd_is_found_and_applied_with_ok(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, sheet, analyzing = detect(qtbot, tmp_path, "offset", Scenario.CLEAN)

    # Like most drives, the virtual drive reads the first pregap before sector
    # zero, but nothing past the lead-out.
    assert analyzing.overread.text() == "Only Lead In"
    assert analyzing.found.text() == "EAC Offset CD"
    assert analyzing.sample_offset.text() == "+30"
    assert analyzing.close_button.text() == "OK"
    analyzing.apply_button.click()
    with qtbot.waitSignal(analyzing.finished):
        analyzing.close_button.click()

    read, overread = controls(sheet)
    assert read.value() == 30 and not overread.isChecked()
    sheet.accept()
    identity = window.controller.drive_identity
    assert identity is not None
    saved = window.controller.drive_offsets.load(identity)
    assert saved is not None
    assert (saved.frames, saved.origin) == (30, OffsetOrigin.TEST_CD)


def test_one_accuraterip_cd_gives_its_offset_and_overread_as_eac(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, sheet, analyzing = detect(qtbot, tmp_path, "quick", Scenario.LEAD_OUT)

    assert analyzing.overread.text() == "Only Lead Out"
    assert analyzing.found.text().endswith("Open Horizons · short test disc")
    assert analyzing.sample_offset.text() == "+47"
    analyzing.apply_button.click()
    with qtbot.waitSignal(analyzing.finished):
        analyzing.close_button.click()

    # A positive offset reads into the lead-out, which this drive reads.
    read, overread = controls(sheet)
    assert read.value() == 47 and overread.isChecked()
    sheet.accept()
    identity = window.controller.drive_identity
    assert identity is not None
    saved = window.controller.drive_offsets.load(identity)
    assert saved is not None
    assert (saved.frames, saved.origin) == (47, OffsetOrigin.DETECTED)
    # The CD is kept toward the three discs calibration needs.
    assert len(saved.calibrations) == 1


def test_a_second_run_shows_the_first_one_s_result(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, sheet, analyzing = detect(qtbot, tmp_path, "offset", Scenario.CLEAN)
    with qtbot.waitSignal(analyzing.finished):
        analyzing.close_button.click()
    button = sheet.pages["Offset / Speed"].findChild(QPushButton, "detect_offset")
    assert button is not None
    button.click()
    again = window.active_dialog
    assert isinstance(again, OffsetDetectionDialog)
    assert again.earlier.text() == "+30"
    qtbot.waitUntil(lambda: not again.busy, timeout=30000)
    again.reject()
    sheet.reject()


def test_without_an_audio_cd_the_detection_says_what_it_needs(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    window.controller.audio_drive = None
    messages: list[str] = []
    monkeypatch.setattr(
        window.controller, "_message", lambda _title, text: messages.append(text)
    )

    window.controller.show_offset_detection([], lambda _found: None)

    assert messages and "Insert an audio CD known to AccurateRip" in messages[0]


def report(directory: Path, name: str, **changes: object) -> None:
    body = {
        "started_at": "2026-12-05T18:12:05+00:00",
        "project": {"title": "EAC Offset CD"},
        "options": {"simulate": False, "write_offset": 0},
        "media": {"recorder": {"identifier": "drive-a"}},
        "result": {"status": "Written"},
    }
    for key, value in changes.items():
        section, field = key.split("__")
        body[section][field] = value  # type: ignore[index]
    (directory / f"write-{name}.json").write_text(json.dumps(body))


def test_oac_s_own_test_cd_burns_are_read_from_its_reports(tmp_path: Path) -> None:
    report(tmp_path, "a")
    report(tmp_path, "b", options__simulate=True, options__write_offset=7)
    report(tmp_path, "c", project__title="Album", options__write_offset=9)
    report(tmp_path, "d", media__recorder={"identifier": "drive-b"})
    (tmp_path / "write-e.json").write_text("not json")

    burns = offset_test_burns(tmp_path)

    assert [(burn.recorder, burn.write_offset) for burn in burns] == [
        ("drive-a", 0),
        ("drive-b", 0),
    ]
    assert burned_with(burns, "drive-a") == 0
    assert burned_with(burns, "drive-c") is None
    # Burns at different write offsets leave the disc's own unknown.
    report(tmp_path, "f", options__write_offset=6)
    assert burned_with(offset_test_burns(tmp_path), "drive-a") is None


@pytest.mark.parametrize(
    ("burned", "combined", "write"), [(0, True, 24), (24, False, None)]
)
def test_a_test_cd_oac_burned_says_which_offset_it_measures(
    qtbot: QtBot, tmp_path: Path, burned: int, combined: bool, write: int | None
) -> None:
    # EAC's offset CD in the virtual drive measures +30.
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.controller.load_virtual("offset")
    drive = window.controller.audio_drive
    assert isinstance(drive, HardwareDrive) and drive.identity is not None
    record = typed_zero(drive.identity)
    service = provider(tmp_path, ScriptedTransport(Response(404, b"")))

    found = detect_read_offset(
        drive,
        record,
        service,
        CancellationToken(),
        FetchMode.OFFLINE,
        album="",
        burned_with=burned,
    )

    assert found.offset == 30
    assert (found.combined, found.write_offset) == (combined, write)
    if combined:
        # Read +6, measured +30 with no write offset: the write offset is +24.
        # The typed 0 is not used: the read offset is AccurateRip's +6, and
        # Apply saves it as published in place of the typed value.
        assert found.read_offset == (6, "AccurateRip, 255 drives")
        assert found.read_to_apply == 6
        assert (found.record.frames, found.record.origin) == (
            6,
            OffsetOrigin.PUBLISHED,
        )
        assert found.detail == (
            "The write offset uses the read offset +6 (AccurateRip, 255 drives). "
            "An entered read offset is used only when none is measured or "
            "published. Apply sets Read Offset +6 and Write Offset +24."
        )
    else:
        assert (found.record.frames, found.record.origin) == (30, OffsetOrigin.TEST_CD)


def test_apply_on_a_combined_result_sets_the_writer_and_the_read_offset_used(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "openaudiocopy.ui.controller.burned_with", lambda _burns, _recorder: 0
    )
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    window.controller.load_virtual("offset")
    identity = window.controller.drive_identity
    assert identity is not None
    window.controller.drive_offsets.save(typed_zero(identity))
    window.controller.execute("settings_drive")
    sheet = window.active_dialog
    assert isinstance(sheet, SettingsDialog)
    button = sheet.pages["Offset / Speed"].findChild(QPushButton, "detect_offset")
    assert button is not None
    button.click()
    analyzing = window.active_dialog
    assert isinstance(analyzing, OffsetDetectionDialog)
    qtbot.waitUntil(lambda: not analyzing.busy, timeout=30000)

    assert analyzing.sample_offset.text() == "+30 (combined read/write)"
    # The sum is on screen: combined +30 minus the saved read offset +6.
    assert analyzing.read_offset.text() == "+6 (AccurateRip, 255 drives)"
    assert analyzing.write_offset.text() == "+24"
    analyzing.apply_button.click()
    with qtbot.waitSignal(analyzing.finished):
        analyzing.close_button.click()

    read, _overread = controls(sheet)
    combined = sheet.pages["Offset / Speed"].controls["combined_samples"]
    assert isinstance(combined, QSpinBox)
    # The typed 0 gives way to the read offset the write offset came from.
    assert read.value() == 6 and combined.value() == 30
    assert sheet.writer_offset is not None and sheet.writer_offset.value() == 24
    sheet.accept()
    saved = window.controller.drive_offsets.load(identity)
    assert saved is not None
    assert (saved.frames, saved.origin) == (6, OffsetOrigin.PUBLISHED)


def test_configure_accuraterip_keeps_the_read_offset_for_a_combined_cd(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.controller.load_virtual("offset")
    drive = window.controller.audio_drive
    assert isinstance(drive, HardwareDrive) and drive.identity is not None
    record = typed_zero(drive.identity)
    window.controller.drive_offsets.save(record)
    dialog = DriveOffsetDialog(
        drive.identity,
        drive.info.name,
        drive,
        window.controller.drive_offsets,
        provider(tmp_path, ScriptedTransport(Response(404, b""))),
        window,
        burned_with=0,
    )
    qtbot.addWidget(dialog)
    assert dialog.calibrate_button.text() == "Measure with offset test CD"

    dialog.calibrate()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=30000)

    # +30 measured on a CD burned with no write offset is the combined offset.
    assert dialog.record == record
    assert "this is the combined read/write offset" in dialog.status.text()
    assert "write offset is +24" in dialog.status.text()


def test_a_saved_configure_offset_shows_in_drive_options_and_ok_keeps_it(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    window.controller.load_virtual("quick")
    identity = window.controller.drive_identity
    assert identity is not None
    window.controller.execute("settings_drive")
    sheet = window.active_dialog
    assert isinstance(sheet, SettingsDialog)
    read, _overread = controls(sheet)
    configure = sheet.pages["Offset / Speed"].findChild(QPushButton, "configure_offset")
    assert configure is not None
    configure.click()
    offsets = window.active_dialog
    assert isinstance(offsets, DriveOffsetDialog)

    offsets.manual.setValue(6)
    offsets.use_manual()
    offsets.save()

    # Drive Options shows what was saved, and its OK does not save over it.
    assert read.value() == 6
    sheet.accept()
    saved = window.controller.drive_offsets.load(identity)
    assert saved is not None and saved.frames == 6


def test_an_entered_read_offset_works_out_the_write_offset_without_evidence(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.controller.load_virtual("offset")
    drive = window.controller.audio_drive
    assert isinstance(drive, HardwareDrive) and drive.identity is not None
    lookup = provider(tmp_path, ScriptedTransport(Response(404, b"")))

    def detect(record: DriveOffset, typed: int | None = None) -> OffsetDetection:
        return detect_read_offset(
            drive,
            record,
            lookup,
            CancellationToken(),
            FetchMode.OFFLINE,
            album="",
            burned_with=0,
            typed_read=typed,
        )

    # With no measured or published read offset, the one entered gives the
    # write offset: combined = read + write.
    saved = DriveOffset(drive.identity, 6, OffsetOrigin.MANUAL)
    found = detect(saved)
    assert found.combined and found.offset is not None
    assert found.read_offset == (6, "entered by you")
    assert found.write_offset == found.offset - 6
    assert found.read_to_apply == 6 and found.record == saved

    # A value typed in Drive Options and not saved yet comes first, and Apply
    # saves it as the drive's own.
    found = detect(saved, typed=-12)
    assert found.read_offset == (-12, "entered by you")
    assert found.offset is not None and found.write_offset == found.offset + 12
    assert found.record.frames == -12
    assert found.record.origin == OffsetOrigin.MANUAL

    # Without any read offset, only the combined offset is known.
    found = detect(DriveOffset(drive.identity))
    assert found.combined and found.write_offset is None
    assert "Enter the drive's read offset" in found.detail
