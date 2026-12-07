"""Drive Options belong to one drive, as in EAC."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QWidget,
)
from pytestqt.qtbot import QtBot
from support.drive_speed import SpeedBackend
from support.playback_ui import close, window_for

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.models.drive_speed import SpeedReason, SpeedSettings
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.devices.drive_settings import DriveSettingsStore
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.hardware.detection.model import (
    CacheDetection,
    DriveDetection,
    DriveRecord,
    Outcome,
    unknown,
)
from openaudiocopy.devices.hardware.detection.run import detect, detect_overread
from openaudiocopy.devices.hardware.detection.store import decode, encode
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.reading import CURRENT_SPEED, read_speed
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.c2_feature import C2FeatureDialog
from openaudiocopy.ui.workflows.recorders import recording_context
from openaudiocopy.ui.writing.window import WritingWindow

IDENTITY = HardwareIdentity("Example drive", "1.00", "usb", "1234:5678")


def control(dialog: SettingsDialog, page: str, key: str) -> object:
    return dialog.pages[page].controls[key]


def test_drive_settings_store_keeps_only_drive_options(tmp_path: Path) -> None:
    store = DriveSettingsStore(tmp_path)
    assert store.load(IDENTITY) == {}
    store.save(
        IDENTITY,
        {"drive/offset/speed_kbps": 1765, "drive/read/spin_up": True},
    )
    assert store.load(IDENTITY) == {
        "drive/offset/speed_kbps": 1765,
        "drive/read/spin_up": True,
    }
    other = replace(IDENTITY, firmware="2.00")
    assert store.load(other) == {}

    # An unreadable record is set aside; the drive uses the general values.
    store.path(IDENTITY).write_text("[identity]\nnot valid")
    assert store.load(IDENTITY) == {}
    assert store.path(IDENTITY).with_suffix(".unreadable").exists()

    # A value no longer kept per drive is dropped when read.
    path, data = store.prepare(IDENTITY, {"drive/read/spin_up": True})
    path.write_bytes(data + b'drive/gaps/method = "a"\n')
    assert store.load(IDENTITY) == {"drive/read/spin_up": True}


def test_current_speed_sends_no_command_and_returns_to_the_drives_speed() -> None:
    preferences = Preferences()
    preferences.update({"drive/offset/speed_kbps": CURRENT_SPEED})
    settings = read_speed(preferences)
    assert settings == SpeedSettings(reduce_speed=True, keep_current=True)

    backend = SpeedBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    with drive.open(drive.layout.media_id, cancel=token) as session:
        speed = DriveControl(
            session, replace(settings, reduce_speed=True), lambda _: None
        )
        initial = backend.rate
        speed.prepare(token)
        # Discovery changes the speed; it returns to the drive's own speed.
        assert backend.requests[-1] == initial
        speed.restore()
    selected = [
        change
        for change in speed.report.changes
        if change.reason == SpeedReason.SELECTED
    ]
    assert all(change.requested_kbps == initial for change in selected)


def test_each_drive_keeps_its_own_drive_options(qtbot: QtBot, tmp_path: Path) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        drive = controller.audio_drive
        assert isinstance(drive, HardwareDrive) and drive.identity is not None
        controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog)
        speed = control(dialog, "Offset / Speed", "speed_kbps")
        spin_up = control(dialog, "Drive", "spin_up")
        accuraterip = control(dialog, "Offset / Speed", "accuraterip")
        assert isinstance(speed, QComboBox) and isinstance(spin_up, QCheckBox)
        assert isinstance(accuraterip, QCheckBox)
        speed.setCurrentIndex(speed.findData(CURRENT_SPEED))
        spin_up.setChecked(True)
        accuraterip.setChecked(False)
        dialog.accept()

        # Saved for this drive, in the virtual workspace's own folder.
        own = controller.drive_settings.load(drive.identity)
        assert own["drive/offset/speed_kbps"] == CURRENT_SPEED
        assert own["drive/read/spin_up"] is True
        assert controller.settings.get("drive/read/spin_up") is False
        workspace = controller.virtual_workspace
        assert workspace is not None
        assert controller.drive_settings.directory.parent == (
            workspace.offsets.directory.parent
        )
        reading = controller.reading(drive)
        assert reading.speed.keep_current and reading.speed.spin_up
        extraction = controller.start_extraction(tmp_path / "rip")
        assert not extraction.plan.settings.use_accuraterip
        extraction.reject()

        # Another drive starts from the general values.
        other = replace(drive.identity, firmware="other")
        assert controller.drive_settings.load(other) == {}
    finally:
        close(qtbot, window)


def test_combined_offset_is_used_for_reading_and_writing(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        drive = controller.audio_drive
        assert isinstance(drive, HardwareDrive) and drive.identity is not None
        controller.drive_settings.save(
            drive.identity,
            {
                "drive/offset/mode": "combined",
                "drive/offset/combined_samples": 667,
                "drive/writer/write_cd_text": True,
                "drive/writer/write_codes": False,
                "drive/offset/overread": True,
            },
        )
        reading = controller.reading(drive)
        assert reading.correction == 667
        assert "Combined" in reading.offset_description

        # The virtual recorder stands for the loaded virtual drive.
        context = recording_context(controller)
        workspace = controller.virtual_workspace
        assert workspace is not None
        corrections = context.corrections(
            workspace.writer.recorder, CancellationToken()
        )
        assert corrections.write == 0 and corrections.read == 667
        assert corrections.cd_text and not corrections.codes and corrections.overread

        controller.execute("write_disc")
        writer = window.document_windows[-1]
        assert isinstance(writer, WritingWindow)
        qtbot.waitUntil(lambda: not writer.busy and writer.media is not None)
        assert writer.cdtext.isChecked() and not writer.codes.isChecked()
        assert writer.write_options.offsets.overread
        writer.reject()
    finally:
        close(qtbot, window)


def test_detect_read_features_fills_the_sheet_and_saves_with_ok(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    controller = window.controller
    controller.load_virtual("quick", Scenario.LEAD_OUT)
    drive = controller.audio_drive
    assert isinstance(drive, HardwareDrive)

    token = CancellationToken()
    now = 0.0

    def elapsed(seconds: float) -> None:
        nonlocal now
        now += seconds

    monkeypatch.setattr(token, "wait", elapsed)
    record = DriveRecord(detect(drive, token, clock=lambda: now))
    assert record.detection.overread is not None
    assert record.detection.overread.outcome == Outcome.YES

    for answer in ("cancel", "ok"):
        controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog) and dialog.drive_pages is not None
        burst = control(dialog, "Extraction Method", "burst")
        assert isinstance(burst, QRadioButton)
        burst.setChecked(True)
        dialog.drive_pages.apply_detection(record)

        # As in EAC: Secure mode, the detected features, the drive's speeds
        # and Overread; C2 stays off until ticked.
        secure = control(dialog, "Extraction Method", "secure")
        c2 = control(dialog, "Extraction Method", "c2_errors")
        overread = control(dialog, "Offset / Speed", "overread")
        assert isinstance(secure, QRadioButton) and secure.isChecked()
        assert isinstance(c2, QCheckBox) and not c2.isChecked()
        assert isinstance(overread, QCheckBox) and overread.isChecked()
        assert controller.drive_capabilities.load(drive.identity) is None
        if answer == "cancel":
            dialog.reject()
            assert controller.drive_capabilities.load(drive.identity) is None
        else:
            c2.setChecked(True)
            accurate = control(dialog, "Extraction Method", "accurate_stream")
            assert isinstance(accurate, QCheckBox) and accurate.isChecked()
            dialog.accept()

    saved = controller.drive_capabilities.load(drive.identity)
    assert saved is not None and saved.options.use_c2
    assert controller.drive_snapshot().get("drive/extraction/mode") == "secure"
    assert controller.drive_snapshot().get("drive/offset/overread") is True
    configured = controller.audio_drive
    assert isinstance(configured, HardwareDrive)
    assert configured.secure_settings is not None and configured.secure_settings.use_c2


def test_overread_is_detected_at_the_edges_the_disc_has_audio_next_to(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    controller = window.controller
    token = CancellationToken()
    for scenario, outcome in (
        (Scenario.LEAD_OUT, Outcome.YES),
        (Scenario.CLEAN, Outcome.NO),
    ):
        controller.load_virtual("quick", scenario)
        drive = controller.audio_drive
        assert isinstance(drive, HardwareDrive)
        with drive.open(drive.layout.media_id, cancel=token) as session:
            finding = detect_overread(session, drive.layout, token)
        assert finding.outcome == outcome, finding.reason


def test_saved_detections_without_an_overread_result_still_load() -> None:
    record = DriveRecord(
        DriveDetection(
            identity=IDENTITY,
            completed_at="2026-12-03T00:00:00+00:00",
            media_fingerprint="0" * 64,
            cache=CacheDetection(unknown()),
            accurate_stream=unknown(),
            c2_support=unknown(),
        )
    )
    assert record.detection.overread is None
    assert decode(encode(record)) == record
    with_overread = replace(
        record,
        detection=replace(
            record.detection,
            overread=replace(record.detection.accurate_stream, outcome=Outcome.YES),
        ),
    )
    assert decode(encode(with_overread)) == with_overread


def test_detect_write_features_ticks_what_the_recorder_writes(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog) and dialog.drive_pages is not None
        cd_text = control(dialog, "Writer", "write_cd_text")
        codes = control(dialog, "Writer", "write_codes")
        assert isinstance(cd_text, QCheckBox) and isinstance(codes, QCheckBox)
        assert not cd_text.isChecked() and not codes.isChecked()

        dialog.drive_pages.write_features_detected(True, None)
        assert cd_text.isChecked() and not codes.isChecked()
        dialog.drive_pages.write_features_detected(None, True)
        assert codes.isChecked()

        read = control(dialog, "Offset / Speed", "read_samples")
        assert isinstance(read, QSpinBox) and read.isEnabled()
    finally:
        close(qtbot, window)


def insert(window: MainWindow, qtbot: QtBot, action: str, notice: str) -> None:
    """Change the virtual drive's disc and wait for the window to see it."""
    workspace = window.controller.virtual_workspace
    assert workspace is not None
    workspace.backend.simulate_media_change(action)
    window.controller.media.poll()
    qtbot.waitUntil(lambda: notice in window.profiles.notice.text(), timeout=5000)


def test_a_blank_cd_r_keeps_the_drive_and_its_own_options(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        drive = controller.audio_drive
        assert isinstance(drive, HardwareDrive) and drive.identity is not None
        identity = drive.identity

        insert(window, qtbot, "blank", "The CD in the drive is blank.")
        assert controller.audio_drive is None
        assert controller.media.media_present is True
        assert controller.drive_identity == identity

        # The same drive's options: its writer controls and its own offset.
        controller.execute("settings_drive")
        dialog = window.active_dialog
        assert isinstance(dialog, SettingsDialog)
        writer = dialog.pages["Writer"]
        for name in ("writer_offset", "create_offset_test_cd", "writer_features"):
            widget = writer.findChild(QWidget, name)
            assert widget is not None and widget.isEnabled(), name
        read = control(dialog, "Offset / Speed", "read_samples")
        assert isinstance(read, QSpinBox) and read.toolTip() == "Saved for this drive."
        read.setValue(42)
        dialog.accept()
        saved = controller.drive_offsets.load(identity)
        assert saved is not None and saved.frames == 42

        # Reading features waits for an audio CD, and says so.
        messages: list[str] = []
        monkeypatch.setattr(
            controller, "_message", lambda _title, text: messages.append(text)
        )
        controller.show_drive_features()
        assert messages == ["Insert an audio CD to detect this drive's read features."]

        # A DVD is named too; the audio CD brings the same drive's offset back.
        insert(window, qtbot, "dvd", "The drive holds a DVD, not an audio CD.")
        insert(window, qtbot, "insert", "")
        qtbot.waitUntil(lambda: controller.audio_drive is not None, timeout=5000)
        controller.execute("settings_drive")
        again = window.active_dialog
        assert isinstance(again, SettingsDialog)
        offset = control(again, "Offset / Speed", "read_samples")
        assert isinstance(offset, QSpinBox) and offset.value() == 42
        again.reject()
    finally:
        close(qtbot, window)


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        (Scenario.DENSE_ERRORS, "C2 error information found"),
        (Scenario.STEADY_C2, "Probably not C2 capable"),
    ],
)
def test_examine_c2_feature_scans_the_virtual_disc(
    qtbot: QtBot, tmp_path: Path, scenario: Scenario, expected: str
) -> None:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.load_virtual("quick", scenario)
    try:
        controller.execute("settings_drive")
        settings = window.active_dialog
        assert isinstance(settings, SettingsDialog)
        examine = settings.pages["Extraction Method"].findChild(
            QPushButton, "examine_c2_feature"
        )
        assert isinstance(examine, QPushButton) and examine.isEnabled()

        examine.click()
        dialog = window.active_dialog
        assert isinstance(dialog, C2FeatureDialog)
        qtbot.waitUntil(lambda: dialog.examination is not None, timeout=20000)
        assert dialog.status.text() == expected
        assert dialog.close_button.text() == "OK"
        dialog.close_button.click()
        qtbot.waitUntil(lambda: window.active_dialog is settings)
        settings.reject()
    finally:
        close(qtbot, window)


def test_cancel_stops_examine_c2_feature_and_keeps_its_window(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    def wait_for_cancel(
        _drive: object, cancel: CancellationToken, **_kwargs: object
    ) -> None:
        # Waiting raises once the dialog cancels the scan.
        cancel.wait(60)

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.c2_feature.examine_c2", wait_for_cancel
    )
    backend = SpeedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    dialog = C2FeatureDialog(drive)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.busy)

    dialog.close_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)

    assert dialog.isVisible()
    assert dialog.status.text() == "Test canceled - Up to now NO C2 errors found"
    assert dialog.close_button.text() == "OK"
    dialog.close_button.click()
    assert not dialog.isVisible()


@pytest.mark.parametrize(
    ("scenario", "label", "method"),
    [
        (Scenario.CLEAN, "Read command MMC 1", "mmc-1"),
        (Scenario.DENSITY_ONLY, "Read command Density", "density-1"),
    ],
)
def test_autodetect_read_command_shows_the_result_and_saves_with_ok(
    qtbot: QtBot, tmp_path: Path, scenario: Scenario, label: str, method: str
) -> None:
    from openaudiocopy.ui.workflows.read_command_detection import (
        ReadCommandDetectionDialog,
    )

    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    controller = window.controller
    # Autodetect needs a track of 2000 sectors, which only the full album has.
    controller.load_virtual("horizons", scenario)
    drive = controller.audio_drive
    assert isinstance(drive, HardwareDrive) and drive.identity is not None

    controller.execute("settings_drive")
    dialog = window.active_dialog
    assert isinstance(dialog, SettingsDialog)
    button = dialog.pages["Drive"].findChild(QPushButton, "autodetect_read_command")
    assert isinstance(button, QPushButton) and button.isEnabled()
    button.click()
    detection = next(
        child
        for child in window.findChildren(ReadCommandDetectionDialog)
        if child.isVisible()
    )
    qtbot.waitUntil(lambda: not detection.busy, timeout=30000)
    assert detection.detection is not None, detection.status.text()
    detection.apply_button.click()

    choice = control(dialog, "Drive", "command")
    assert isinstance(choice, QComboBox) and choice.currentText() == label
    dialog.accept()

    saved = controller.drive_settings.load(drive.identity)
    assert saved["drive/read/method"] == method
    loaded = controller.audio_drive
    assert isinstance(loaded, HardwareDrive)
    assert loaded.audio_reading.method.value == method
