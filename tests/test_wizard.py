"""Setup navigation cannot mutate preferences until Finish."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox, QLineEdit, QWizard
from pytestqt.qtbot import QtBot
from support.setup_service import make_setup

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import ConfigurationWizard, SettingsDialog
from openaudiocopy.ui.settings.wizard import SetupPage


@pytest.fixture
def preferences(tmp_path: Path) -> Preferences:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"naming/scheme": "original", "drive/extraction/mode": "secure"})
    return settings


def advance(wizard: ConfigurationWizard, qtbot: QtBot, target: SetupPage) -> None:
    while wizard.currentId() < target:
        qtbot.waitUntil(lambda: not wizard.busy, timeout=10000)
        wizard.next()
    qtbot.waitUntil(lambda: not wizard.busy, timeout=10000)


def test_cancel_preserves_settings_and_drive_names(
    qtbot: QtBot, preferences: Preferences
) -> None:
    service = make_setup(preferences)
    wizard = ConfigurationWizard(service=service)
    qtbot.addWidget(wizard)
    wizard.show()
    advance(wizard, qtbot, SetupPage.DRIVES)
    wizard.drives.name.setText("Upper drive")
    wizard.drives.name.textEdited.emit("Upper drive")
    advance(wizard, qtbot, SetupPage.EXTRACTION)
    wizard.extraction.mode.setCurrentText("Burst")
    wizard.next()
    wizard.encoder._add(codec="opus")
    wizard.back()
    assert wizard.extraction.mode.currentText() == "Burst"
    wizard.next()
    assert any(p.codec == "opus" for p in wizard.encoder.output_presets())
    wizard.reject()
    assert preferences.get("drive/extraction/mode") == "secure"
    assert preferences.get("naming/scheme") == "original"
    assert not service.names.path.exists()


def test_finish_applies_reviewed_settings_and_preserves_existing_presets(
    qtbot: QtBot, preferences: Preferences
) -> None:
    service = make_setup(preferences)
    original = preferences.output_presets
    wizard = ConfigurationWizard(service=service)
    qtbot.addWidget(wizard)
    wizard.show()
    advance(wizard, qtbot, SetupPage.DRIVES)
    wizard.drives.name.setText("Upper drive")
    wizard.drives.name.textEdited.emit("Upper drive")
    advance(wizard, qtbot, SetupPage.EXTRACTION)
    wizard.extraction.mode.setCurrentText("Burst")
    wizard.encoder._add(codec="flac")
    wizard.metadata.show_options()
    options = wizard.metadata.options_dialog
    assert options is not None and options.contact is not None
    options.contact.setText("test@example.invalid")
    options.accept()
    wizard.filename.naming.setCurrentIndex(1)
    advance(wizard, qtbot, SetupPage.FINISH)
    assert wizard.finish_page.value("Reading", "Reading mode:") == "Burst"
    assert not preferences.get("general/setup_completed")
    wizard.accept()
    qtbot.waitUntil(lambda: not wizard.busy)
    assert wizard.result() == QWizard.DialogCode.Accepted
    loaded = Preferences(preferences.path)
    assert loaded.get("general/setup_completed")
    assert loaded.get("drive/extraction/mode") == "burst"
    assert loaded.get("metadata/musicbrainz/contact") == "test@example.invalid"
    assert loaded.output_presets[: len(original)] == original
    assert loaded.get("naming/scheme") == "%tracknr2% %title%"
    assert loaded.get("metadata/musicbrainz/contact") == "test@example.invalid"
    assert "Upper drive" in service.names.path.read_text()


def test_skip_detection_preserves_read_mode(
    qtbot: QtBot, preferences: Preferences
) -> None:
    preferences.update({"drive/extraction/mode": "secure"})
    wizard = ConfigurationWizard(service=make_setup(preferences))
    qtbot.addWidget(wizard)
    wizard.show()
    advance(wizard, qtbot, SetupPage.FINISH)
    assert wizard.finish_page.value("Reading", "Reading mode:") == "Secure"
    wizard.accept()
    qtbot.waitUntil(lambda: not wizard.busy)
    assert preferences.get("drive/extraction/mode") == "secure"
    assert preferences.get("naming/scheme") == "original"


@pytest.mark.parametrize("folder", ["", "%albumartist%/%year% - %albumtitle%"])
def test_current_naming_restores_opening_templates_when_finished(
    qtbot: QtBot, preferences: Preferences, folder: str
) -> None:
    filename = "%tracknr2%__%title%"
    preferences.update({"naming/folder": folder, "naming/scheme": filename})
    wizard = ConfigurationWizard(service=make_setup(preferences))
    qtbot.addWidget(wizard)
    wizard.show()
    advance(wizard, qtbot, SetupPage.FILENAME)

    for index in range(1, wizard.filename.naming.count()):
        wizard.filename.naming.setCurrentIndex(index)
        wizard.filename.naming.setCurrentIndex(0)
        assert wizard.filename.folder.text() == folder
        assert wizard.filename.filename.text() == filename

    advance(wizard, qtbot, SetupPage.FINISH)
    with qtbot.waitSignal(wizard.accepted, timeout=5000):
        wizard.accept()
    loaded = Preferences(preferences.path)
    assert loaded.get("naming/folder") == folder
    assert loaded.get("naming/scheme") == filename


def test_editor_settings_dependencies_and_cancel(
    qtbot: QtBot, preferences: Preferences
) -> None:
    dialog = SettingsDialog("editor", settings=preferences)
    qtbot.addWidget(dialog)
    controls = dialog.pages["Editor"].controls
    temporary_path = controls["temporary_path"]
    follow = controls["follow_playback"]
    assert isinstance(temporary_path, QLineEdit)
    assert isinstance(follow, QCheckBox)
    assert temporary_path.isEnabled()
    assert set(controls) == {"follow_playback", "temporary_path"}
    temporary_path.setText("/not-a-real-demo-path")
    follow.click()

    dialog.reject()

    assert "editor/general/temporary_path" not in preferences.snapshot.values


def test_identify_preserves_staged_name_and_can_finish_without_disc(
    qtbot: QtBot,
    preferences: Preferences,
) -> None:
    from openaudiocopy.demo.backend import DemoBackend

    service = make_setup(preferences)
    wizard = ConfigurationWizard(service=service)
    qtbot.addWidget(wizard)
    wizard.show()
    advance(wizard, qtbot, SetupPage.DRIVES)
    wizard.drives.name.setText("Upper")
    wizard.drives.name.textEdited.emit("Upper")
    wizard.move_tray(opened=True)
    qtbot.waitUntil(lambda: not wizard.busy)
    backend = service.hardware.backend
    assert isinstance(backend, DemoBackend)
    assert backend.tray_open
    assert wizard.drives.name.text() == "Upper"
    assert not wizard.drives.detect.isEnabled()
    assert wizard.drives.lookup.isEnabled()
    advance(wizard, qtbot, SetupPage.FINISH)
    wizard.accept()
    qtbot.waitUntil(lambda: not wizard.busy)
    assert preferences.get("general/setup_completed")


def test_cancel_waits_for_running_setup_worker(
    qtbot: QtBot,
    preferences: Preferences,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from threading import Event, get_ident

    from openaudiocopy.core.control import CancellationToken

    service = make_setup(preferences)
    started = Event()
    main_thread = get_ident()

    def discover(cancel: CancellationToken) -> tuple[()]:
        assert get_ident() != main_thread
        started.set()
        while True:
            cancel.wait(0.01)

    monkeypatch.setattr(service, "discover", discover)
    wizard = ConfigurationWizard(service=service)
    qtbot.addWidget(wizard)
    wizard.show()
    wizard.next()
    assert wizard.currentId() == SetupPage.EAC_IMPORT
    wizard.next()
    qtbot.waitUntil(started.is_set)
    wizard.reject()
    assert wizard.busy
    qtbot.waitUntil(lambda: not wizard.busy)
    assert wizard.result() == QWizard.DialogCode.Rejected
    assert not preferences.get("general/setup_completed")


def test_controller_setup_keeps_unsaved_album_edits_and_updates_drive_label(
    qtbot: QtBot,
    preferences: Preferences,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.ui.main_window import MainWindow

    window = MainWindow(settings=preferences)
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    from dataclasses import replace

    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.devices.hardware.interfaces import DeviceListing

    workspace = window.controller.virtual_workspace
    assert workspace is not None
    discover = workspace.backend.discover

    def named_discovery(cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        return tuple(
            replace(item, naming_id="boot-scoped-id") for item in discover(cancel)
        )

    monkeypatch.setattr(workspace.backend, "discover", named_discovery)
    window.show()
    window.controller.disc.title = "Unsaved album title"
    window.controller._configuration_wizard()
    wizard = window.active_dialog
    assert isinstance(wizard, ConfigurationWizard)
    advance(wizard, qtbot, SetupPage.DRIVES)
    wizard.drives.name.setText("Desk drive")
    wizard.drives.name.textEdited.emit("Desk drive")
    advance(wizard, qtbot, SetupPage.FINISH)
    with qtbot.waitSignal(wizard.accepted, timeout=5000):
        wizard.accept()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert window.controller.disc.title == "Unsaved album title"
    assert "Desk drive" in window.drive.selector.currentText()
    window.controller.media.loaded(workspace.drive)
    assert "Desk drive" in window.drive.selector.currentText()
    assert window.controller.virtual_workspace is not None
    assert window.controller.drive_names.path.is_relative_to(
        window.controller.virtual_workspace.library_path.parent
    )
    assert preferences.path is not None
    assert not (preferences.path.parent / "drive-names.cfg").exists()
    window.close()


def test_new_wizard_offers_eacs_four_read_modes(
    preferences: Preferences, qtbot: QtBot
) -> None:
    wizard = ConfigurationWizard(service=make_setup(preferences))
    qtbot.addWidget(wizard)
    assert [
        wizard.extraction.mode.itemData(i)
        for i in range(wizard.extraction.mode.count())
    ] == ["secure", "paranoid", "fast", "burst"]
    assert not wizard.extraction.mode.property("unimplemented")


def test_detection_progress_stays_enabled_and_stop_cancels_without_saving(
    qtbot: QtBot, preferences: Preferences, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import Callable

    from openaudiocopy.application.setup import SetupDrive
    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.devices.hardware.detection.model import DetectionProgress

    service = make_setup(preferences)

    def detect(
        _item: SetupDrive,
        cancel: CancellationToken,
        progress: Callable[[DetectionProgress], None],
    ) -> SetupDrive:
        progress(DetectionProgress("Detecting audio caching", 250, 12))
        cancel.wait(10)
        pytest.fail("Detection was not cancelled")

    monkeypatch.setattr(service, "detect", detect)
    wizard = ConfigurationWizard(service=service)
    qtbot.addWidget(wizard)
    wizard.show()
    advance(wizard, qtbot, SetupPage.DRIVES)

    wizard.drives.detect.click()
    qtbot.waitUntil(lambda: "250 reads" in wizard.status.text())
    assert wizard.busy
    assert wizard.status.isEnabled() and wizard.activity.isVisible()
    assert not wizard.drives.body.isEnabled()
    assert wizard.stop.isEnabled()
    wizard.stop.click()
    qtbot.waitUntil(lambda: not wizard.busy)

    assert wizard.status.text() == "Stopped"
    assert wizard.drives.body.isEnabled()
    assert not wizard.activity.isVisible()
    assert not service.capabilities.directory.exists()
    wizard.reject()


def test_drive_summary_shows_c2_support_and_the_users_choice(
    qtbot: QtBot, preferences: Preferences
) -> None:
    from dataclasses import replace

    from support.detection import record_for
    from support.scripted_drive import CachedBackend

    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.ui.settings.setup_pages import DrivePage

    service = make_setup(preferences)
    (drive,) = service.discover(CancellationToken())
    page = DrivePage()
    qtbot.addWidget(page)
    page.show()
    page.display(replace(drive, features=record_for(CachedBackend())))

    # The drive returns C2 pointers; using them stays the user's choice.
    assert page.feature_values["C2 error information:"].text() == "Yes, not used"
    assert page.show_test_details.isEnabled()
    assert "C2 error information: Fixture C2 payload" in page.test_details

    page.display(None)
    assert page.feature_values["C2 error information:"].text() == "Not detected"
    assert not page.show_test_details.isEnabled()
    assert not page.test_details
