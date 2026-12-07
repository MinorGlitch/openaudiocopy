"""The beta notice at startup, its Do not show again box and the wizard after it."""

from pathlib import Path

from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings.wizard import ConfigurationWizard
from openaudiocopy.ui.workflows.beta_notice import SHOW_BETA_NOTICE, BetaNoticeDialog


def shown_window(qtbot: QtBot, settings: Preferences) -> MainWindow:
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.show()
    return window


def test_the_notice_is_shown_until_the_user_turns_it_off(
    qtbot: QtBot, tmp_path: Path
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    dialog = BetaNoticeDialog(settings)
    qtbot.addWidget(dialog)

    dialog.accept()
    assert Preferences(tmp_path / "current.cfg").get(SHOW_BETA_NOTICE) is True

    dialog = BetaNoticeDialog(settings)
    qtbot.addWidget(dialog)
    dialog.hide_notice.setChecked(True)
    dialog.reject()
    assert Preferences(tmp_path / "current.cfg").get(SHOW_BETA_NOTICE) is False


def test_the_wizard_follows_the_notice_on_a_first_run(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = shown_window(qtbot, Preferences(tmp_path / "current.cfg"))

    window.controller.show_startup_notices(offer_setup=True)

    notice = window.active_dialog
    assert isinstance(notice, BetaNoticeDialog)
    assert notice.isVisible()
    notice.accept()
    assert isinstance(window.active_dialog, ConfigurationWizard)
    window.active_dialog.reject()


def test_a_virtual_start_shows_the_notice_without_the_wizard(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = shown_window(qtbot, Preferences(tmp_path / "current.cfg"))

    window.controller.show_startup_notices(offer_setup=False)

    notice = window.active_dialog
    assert isinstance(notice, BetaNoticeDialog)
    notice.accept()
    assert window.active_dialog is None


def test_a_hidden_notice_goes_straight_to_the_wizard(
    qtbot: QtBot, tmp_path: Path
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({SHOW_BETA_NOTICE: False})
    window = shown_window(qtbot, settings)

    window.controller.show_startup_notices(offer_setup=True)

    assert isinstance(window.active_dialog, ConfigurationWizard)
    window.active_dialog.reject()
