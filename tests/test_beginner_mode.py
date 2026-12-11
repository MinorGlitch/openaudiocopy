"""EAC's beginner mode: its switch, what turning it on resets, and what it hides."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QCheckBox, QMessageBox, QWizard
from pytestqt.qtbot import QtBot
from support.setup_service import make_setup
from support.writing import writer

from openaudiocopy.application.beginner import DriveStores, beginner_drive_files
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.devices.drive_settings import DriveSettingsStore
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.offsets.model import DriveOffset, OffsetOrigin
from openaudiocopy.devices.offsets.store import OffsetStore
from openaudiocopy.devices.writing.offsets import WriterOffset, WriterOffsetStore
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.model import SettingsSnapshot
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import ConfigurationWizard, SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage
from openaudiocopy.ui.settings.wizard import SetupPage
from openaudiocopy.ui.theme import apply_preferences

PUBLISHED_DIGEST = "a" * 64
# Values a user changed away from what beginner mode sets.
ADVANCED = {
    "extraction/sync_track_junctions": False,
    "extraction/fill_missing_samples": False,
    "general/display_frames": False,
    "drive/offset/mode": "combined",
    "drive/offset/combined_samples": 30,
    "drive/offset/overread": True,
}
MP3 = OutputPreset(identifier="mp3", name="MP3", settings=Mp3Settings())


def drive(model: str) -> HardwareIdentity:
    return HardwareIdentity(model, "1.00", "virtual", "tests")


@pytest.fixture
def stores(tmp_path: Path) -> DriveStores:
    return DriveStores(
        settings=DriveSettingsStore(tmp_path / "drive-settings"),
        offsets=OffsetStore(tmp_path / "drive-offsets"),
        writers=WriterOffsetStore(tmp_path / "writer-offsets"),
    )


@pytest.fixture
def settings(tmp_path: Path) -> Preferences:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(ADVANCED, outputs=(OutputPreset(), MP3))
    return settings


def answer(monkeypatch: pytest.MonkeyPatch, button: QMessageBox.StandardButton) -> list:
    asked: list = []

    def question(*args: object) -> QMessageBox.StandardButton:
        asked.append(args)
        return button

    monkeypatch.setattr(QMessageBox, "question", question)
    return asked


def switch(dialog: SettingsDialog) -> QCheckBox:
    control = dialog.pages["Tools"].controls["beginner_mode"]
    assert isinstance(control, QCheckBox)
    return control


def published(identity: HardwareIdentity, frames: int) -> DriveOffset:
    return DriveOffset(
        identity=identity,
        frames=frames,
        origin=OffsetOrigin.PUBLISHED,
        published_frames=frames,
        published_sha256=PUBLISHED_DIGEST,
    )


# Turning it on


@pytest.mark.parametrize(
    ("button", "kept"),
    [(QMessageBox.StandardButton.Yes, True), (QMessageBox.StandardButton.No, False)],
)
def test_turning_beginner_mode_on_asks_first(
    qtbot: QtBot,
    settings: Preferences,
    monkeypatch: pytest.MonkeyPatch,
    button: QMessageBox.StandardButton,
    kept: bool,
) -> None:
    asked = answer(monkeypatch, button)
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)

    switch(dialog).setChecked(True)

    assert len(asked) == 1
    assert "reset some other options" in str(asked[0][2])
    assert switch(dialog).isChecked() == kept

    # Turning it off again asks nothing.
    switch(dialog).setChecked(False)
    assert len(asked) == 1


def test_ok_sets_the_options_it_hides_and_keeps_one_output_preset(
    qtbot: QtBot, settings: Preferences, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer(monkeypatch, QMessageBox.StandardButton.Yes)
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)

    switch(dialog).setChecked(True)
    dialog.accept()

    saved = Preferences(settings.path)
    assert saved.get("tools/beginner_mode")
    assert saved.get("extraction/sync_track_junctions")
    assert saved.get("extraction/fill_missing_samples")
    assert saved.get("general/display_frames")
    # The general values, which a drive without its own uses.
    assert saved.get("drive/offset/mode") == "read"
    assert saved.get("drive/offset/combined_samples") == 0
    assert not saved.get("drive/offset/overread")
    # EAC's additional external compression is turned off: later presets
    # are kept, unticked.
    assert [preset.enabled for preset in saved.output_presets] == [True, False]


def test_turning_it_off_restores_nothing(
    qtbot: QtBot, settings: Preferences, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer(monkeypatch, QMessageBox.StandardButton.Yes)
    settings.update({"tools/beginner_mode": True})
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)

    switch(dialog).setChecked(False)
    dialog.accept()

    saved = Preferences(settings.path)
    assert not saved.get("tools/beginner_mode")
    assert not saved.get("extraction/sync_track_junctions")
    assert [preset.enabled for preset in saved.output_presets] == [True, True]


def test_ok_resets_every_saved_drive_unless_accuraterip_set_its_offset(
    qtbot: QtBot,
    settings: Preferences,
    stores: DriveStores,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = {
        "drive/offset/mode": "combined",
        "drive/offset/combined_samples": 12,
        "drive/offset/overread": True,
        "drive/offset/speed_kbps": 1411,
    }
    typed, configured, listed = drive("Typed"), drive("Configured"), drive("Listed")
    stores.settings.save(typed, own)
    stores.settings.save(configured, own)
    stores.offsets.save(DriveOffset(typed, 6, OffsetOrigin.MANUAL))
    stores.offsets.save(published(configured, 6))
    # A drive AccurateRip set up that uses the general values.
    stores.offsets.save(published(listed, 102))
    stores.writers.save(WriterOffset(identity=typed, frames=-6))

    answer(monkeypatch, QMessageBox.StandardButton.Yes)
    dialog = SettingsDialog(
        "eac",
        settings=settings,
        beginner_drive_files=lambda general: beginner_drive_files(general, stores),
    )
    qtbot.addWidget(dialog)
    switch(dialog).setChecked(True)
    dialog.accept()

    # The offset choices are reset; the read offset and the rest are kept.
    assert stores.settings.load(typed) == {
        **own,
        "drive/offset/mode": "read",
        "drive/offset/combined_samples": 0,
        "drive/offset/overread": False,
    }
    assert stores.offsets.load(typed) == DriveOffset(typed, 6, OffsetOrigin.MANUAL)
    assert stores.settings.load(configured) == own
    # It keeps the general values it used, now as its own.
    assert stores.settings.load(listed) == {
        key: ADVANCED[key]
        for key in (
            "drive/offset/mode",
            "drive/offset/combined_samples",
            "drive/offset/overread",
        )
    }
    record = stores.writers.load(typed)
    assert record is not None and record.frames == 0


def test_drive_files_leave_unchanged_drives_alone(stores: DriveStores) -> None:
    stores.settings.save(drive("Plain"), {"drive/offset/mode": "read"})
    stores.writers.save(WriterOffset(identity=drive("Plain"), frames=0))

    files = beginner_drive_files(SettingsSnapshot(), stores)

    assert files == (
        stores.settings.prepare(
            drive("Plain"),
            {
                "drive/offset/mode": "read",
                "drive/offset/combined_samples": 0,
                "drive/offset/overread": False,
            },
        ),
    )


# Pages


def test_pages_hide_what_beginner_mode_sets(
    qtbot: QtBot, settings: Preferences
) -> None:
    settings.update({"tools/beginner_mode": True})
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)

    assert "Catalog" not in dialog.pages
    extraction = dialog.pages["Extraction"].controls
    for key in ("fill_missing_samples", "sync_track_junctions"):
        assert extraction[key].isHidden()
    assert not extraction["trim_silence"].isHidden()
    assert dialog.pages["General"].controls["display_frames"].isHidden()

    # Hidden options are saved as they are.
    dialog.accept()
    assert not Preferences(settings.path).get("extraction/sync_track_junctions")


def test_every_page_and_option_shows_without_beginner_mode(
    qtbot: QtBot, settings: Preferences
) -> None:
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)

    assert "Catalog" in dialog.pages
    assert not dialog.pages["Extraction"].controls["sync_track_junctions"].isHidden()


def test_drive_options_hide_the_offsets_but_keep_the_speed(
    qtbot: QtBot, settings: Preferences
) -> None:
    settings.update({"tools/beginner_mode": True})
    dialog = SettingsDialog("drive", settings=settings)
    qtbot.addWidget(dialog)

    page = dialog.pages["Offset / Speed"]
    for key in ("read_samples", "combined_samples", "overread", "combined_offset"):
        assert not page.controls[key].isVisibleTo(page)
    for key in ("speed_kbps", "reduce_speed", "accuraterip"):
        assert page.controls[key].isVisibleTo(page)
    writer_offset = dialog.writer_offset
    assert writer_offset is not None
    assert not writer_offset.isVisibleTo(dialog.pages["Writer"])


def test_one_output_preset_is_in_use_at_a_time(
    qtbot: QtBot, settings: Preferences
) -> None:
    settings.update({"tools/beginner_mode": True}, outputs=(OutputPreset(), MP3))
    page = OutputPresetsPage(settings)
    qtbot.addWidget(page)

    # No preset has its own folder: there are no additional presets.
    assert page.own_folder.isHidden()
    assert page.folder.isHidden()
    page.presets.setCurrentRow(1)
    page.enabled.setChecked(False)
    page.enabled.setChecked(True)

    assert [preset.enabled for preset in page.output_presets()] == [False, True]

    page._add(codec="opus")
    assert [preset.enabled for preset in page.output_presets()] == [
        False,
        False,
        True,
    ]


# Menus


@pytest.fixture
def window(qtbot: QtBot, settings: Preferences) -> MainWindow:
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.show()
    return window


HIDDEN = (
    "detect_gaps",
    "test_gaps",
    "cue_current",
    "cue_leftout",
    "cue_corrected",
    "gaps_leave",
    "gaps_previous",
    "gaps_next",
)


def beginner(settings: Preferences, on: bool) -> None:
    settings.update({"tools/beginner_mode": on})
    apply_preferences(settings)


def test_the_main_menu_follows_the_mode(
    window: MainWindow, settings: Preferences
) -> None:
    menus = window.menus
    beginner(settings, True)

    for name in HIDDEN:
        assert not menus.actions[name].isVisible()
    for text in (
        "Catalog Selected Trac&ks",
        "Copy Selected Tracks Index-&Based",
        "&Split WAV By CUE Sheet",
    ):
        assert not menus.submenus[text].menuAction().isVisible()
    assert menus.actions["cue_noncompliant"].text() == "Multiple Track WAV Files..."
    assert menus.split_wav.isVisible()

    beginner(settings, False)

    for name in HIDDEN:
        assert menus.actions[name].isVisible()
    assert menus.actions["cue_noncompliant"].text() == (
        "Multiple WAV Files With Gaps... (Noncompliant)"
    )
    assert not menus.split_wav.isVisible()


def test_split_wav_splits_with_the_gaps(
    window: MainWindow, settings: Preferences
) -> None:
    beginner(settings, True)
    triggered: list[bool] = []
    action = window.menus.actions["split_with_gaps"]
    action.triggered.disconnect()
    action.triggered.connect(lambda: triggered.append(True))

    window.menus.split_wav.trigger()

    assert triggered == [True]


def test_a_hidden_commands_key_does_nothing(
    window: MainWindow, settings: Preferences, qtbot: QtBot
) -> None:
    triggered: list[str] = []
    action: QAction = window.menus.actions["detect_gaps"]
    action.setEnabled(True)
    action.triggered.disconnect()
    action.triggered.connect(lambda: triggered.append("gaps"))

    beginner(settings, True)
    qtbot.keyClick(window, Qt.Key.Key_F4)
    assert triggered == []

    beginner(settings, False)
    qtbot.keyClick(window, Qt.Key.Key_F4)
    assert triggered == ["gaps"]


def test_the_layout_editor_appends_files_one_way(
    qtbot: QtBot, tmp_path: Path, settings: Preferences
) -> None:
    beginner(settings, True)
    window, _backend = writer(qtbot, tmp_path)
    actions = window.menu_actions

    assert actions["append"].text() == "Append Files As New Track..."
    assert not actions["append_pregaps"].isVisible()
    assert not actions["append_indices"].isVisible()

    beginner(settings, False)

    assert actions["append"].text() == "Append Files As New Track (Index &1)..."
    assert actions["append_pregaps"].isVisible()


# Configuration Wizard


def test_a_first_setup_offers_beginner_mode_and_turns_it_on(
    qtbot: QtBot, settings: Preferences
) -> None:
    wizard = ConfigurationWizard(service=make_setup(settings))
    qtbot.addWidget(wizard)
    wizard.show()
    assert wizard.beginner.isChecked()

    while wizard.currentId() < SetupPage.FINISH:
        qtbot.waitUntil(lambda: not wizard.busy)
        wizard.next()
    qtbot.waitUntil(lambda: not wizard.busy)
    wizard.accept()
    qtbot.waitUntil(lambda: not wizard.busy)

    assert wizard.result() == QWizard.DialogCode.Accepted
    assert wizard.beginner_turned_on
    saved = Preferences(settings.path)
    assert saved.get("tools/beginner_mode")
    assert saved.get("extraction/sync_track_junctions")
    assert saved.get("drive/offset/mode") == "read"
    # The wizard's own output presets stay as chosen.
    assert [preset.enabled for preset in saved.output_presets] == [True, True]


def test_a_later_setup_shows_the_current_mode(
    qtbot: QtBot, settings: Preferences
) -> None:
    settings.update({"general/setup_completed": True})
    wizard = ConfigurationWizard(service=make_setup(settings))
    qtbot.addWidget(wizard)

    assert not wizard.beginner.isChecked()
