"""The configuration wizard's Data from EAC page, in the virtual workspace."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.setup_service import make_setup
from support.virtual_disc import load_virtual

from openaudiocopy.importing.database import LibraryImport
from openaudiocopy.library.model import AlbumMetadata, DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings.wizard import ConfigurationWizard, SetupPage
from openaudiocopy.ui.workflows import database_import
from openaudiocopy.ui.workflows.profile_import import ProfileImportDialog

EAC_PROFILE = Path(__file__).parent / "fixtures/eac/fresh-typed.cfw"


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite",
    )
    qtbot.addWidget(window)
    window.show()
    load_virtual(window.controller, "quick")
    return window


def open_eac_page(window: MainWindow, qtbot: QtBot) -> ConfigurationWizard:
    window.controller.execute("wizard")
    wizard = window.active_dialog
    assert isinstance(wizard, ConfigurationWizard)
    wizard.next()
    assert wizard.currentId() == SetupPage.EAC_IMPORT
    return wizard


def choose_file(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda *_args: (str(path), ""),
    )


def test_the_eac_page_comes_right_after_welcome(qtbot: QtBot, tmp_path: Path) -> None:
    wizard = ConfigurationWizard(
        service=make_setup(Preferences(tmp_path / "current.cfg"))
    )
    qtbot.addWidget(wizard)
    wizard.show()

    wizard.next()

    assert wizard.currentId() == SetupPage.EAC_IMPORT
    # Opened without the main window, there are no stores to import into.
    assert not wizard.eac_import.import_profile.isEnabled()
    assert not wizard.eac_import.import_database.isEnabled()
    wizard.reject()


def test_an_eac_profile_imported_from_the_wizard_is_saved_at_once(
    window: MainWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wizard = open_eac_page(window, qtbot)
    choose_file(monkeypatch, EAC_PROFILE)

    wizard.eac_import.import_profile.click()
    dialog = window.active_dialog
    assert isinstance(dialog, ProfileImportDialog)
    assert dialog.parentWidget() is wizard
    qtbot.waitUntil(lambda: dialog.incoming is not None)
    dialog.name.setText("From EAC")
    dialog.save_button.click()
    # The import window closes itself once the profile is saved.
    qtbot.waitUntil(lambda: bool(wizard.eac_import.result.text()))

    assert window.active_dialog is wizard
    assert wizard.eac_import.result.text() == "Imported the profile From EAC."
    profiles = window.controller.profiles.directory
    assert load_profile(profiles / "From EAC.cfg").name == "From EAC"
    wizard.reject()


def test_an_eac_database_imported_from_the_wizard_goes_to_the_virtual_library(
    window: MainWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    record = DiscRecord(AlbumMetadata(title="From EAC"), (TrackRecord(1, "Track"),))
    monkeypatch.setattr(
        database_import,
        "prepare_database",
        lambda _path, _token: LibraryImport((record,), ()),
    )
    workspace = window.controller.virtual_workspace
    assert workspace is not None
    # The library already holds the loaded virtual disc.
    before = Library(workspace.library_path).count()
    wizard = open_eac_page(window, qtbot)
    choose_file(monkeypatch, tmp_path / "eac.sdf")

    wizard.eac_import.import_database.click()
    dialog = window.active_dialog
    assert isinstance(dialog, database_import.DatabaseImportDialog)
    qtbot.waitUntil(lambda: dialog.model is not None)
    dialog.import_button.click()
    # The import window closes itself once the CDs are in the library.
    qtbot.waitUntil(lambda: bool(wizard.eac_import.result.text()))

    assert window.active_dialog is wizard
    assert wizard.eac_import.result.text().startswith("Imported the EAC database.")
    assert Library(workspace.library_path).count() == before + 1
    assert Library(tmp_path / "library.sqlite").count() == 0
    wizard.reject()
