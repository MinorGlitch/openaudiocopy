"""Appearance changes must persist, remain reversible and follow system signals."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QPushButton,
    QStyle,
    QStyleOptionSlider,
)
from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.theme import ThemeController, apply_theme


@pytest.fixture
def appearance(qapp: QApplication) -> Iterator[ThemeController]:
    apply_theme(qapp)
    controller = qapp.findChild(ThemeController)

    assert controller is not None

    yield controller
    apply_theme(qapp)
    qapp.processEvents()


def test_theme_switch_updates_existing_controls_and_clears_stock_colors(
    appearance: ThemeController,
    qapp: QApplication,
    qtbot: QtBot,
) -> None:
    button = QPushButton("Existing control")
    qtbot.addWidget(button)

    for mode, dark in (("light", False), ("dark", True)):
        appearance.apply("stock", mode)
        qtbot.waitUntil(
            lambda dark=dark: (
                (button.palette().color(QPalette.ColorRole.Window).lightnessF() < 0.5)
                == dark
            )
        )

        assert button.style().objectName() == "fusion"
        assert qapp.palette().color(QPalette.ColorRole.Base) != qapp.palette().color(
            QPalette.ColorRole.AlternateBase
        )

    appearance.apply("native", "auto")
    qtbot.waitUntil(lambda: qapp.palette().resolveMask() == 0)

    assert button.style().objectName() == appearance.native_style


def test_stock_auto_tracks_appearance_notifications(
    appearance: ThemeController,
    qapp: QApplication,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    appearance.apply("stock", "auto")
    # Model system notifications even on offscreen platforms, without changing
    # the OS preference or switching the controller away from Auto.
    hints = qapp.styleHints()

    for scheme in (Qt.ColorScheme.Dark, Qt.ColorScheme.Light):
        monkeypatch.setattr(hints, "colorScheme", lambda scheme=scheme: scheme)
        hints.colorSchemeChanged.emit(scheme)
        expected_dark = scheme == Qt.ColorScheme.Dark
        qtbot.waitUntil(
            lambda expected_dark=expected_dark: (
                (qapp.palette().color(QPalette.ColorRole.Window).lightnessF() < 0.5)
                == expected_dark
            )
        )


def test_appearance_accept_persists_and_cancel_does_not_change_theme(
    appearance: ThemeController,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)
    controls = dialog.pages["General"].controls
    theme, mode = controls["theme"], controls["appearance"]

    assert isinstance(theme, QComboBox) and isinstance(mode, QComboBox)
    assert not theme.property("unimplemented")

    theme.setCurrentText("OpenAudioCopy")
    mode.setCurrentText("Dark")
    dialog.accept()
    reloaded = Preferences(settings.path)

    assert reloaded.get("general/theme") == "stock"
    assert reloaded.get("general/appearance") == "dark"
    assert appearance.theme == "stock" and appearance.color_scheme == "dark"

    cancelled = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(cancelled)
    theme = cancelled.pages["General"].controls["theme"]

    assert isinstance(theme, QComboBox)

    theme.setCurrentText("System native")
    cancelled.reject()

    assert appearance.theme == "stock"
    assert Preferences(settings.path).get("general/theme") == "stock"


def test_loading_profile_applies_its_appearance(
    appearance: ThemeController,
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite")
    qtbot.addWidget(window)
    settings.update({"general/theme": "stock", "general/appearance": "dark"})
    window.controller._store_profile("Dark workspace")
    settings.update({"general/theme": "native", "general/appearance": "auto"})
    window.controller.execute("load_profile")

    assert appearance.theme == "stock" and appearance.color_scheme == "dark"


@pytest.mark.parametrize("position", [0, 500, 1000])
def test_playback_bar_survives_profile_loads_resizing_and_cover_toggle(
    appearance: ThemeController,
    qapp: QApplication,
    qtbot: QtBot,
    tmp_path: Path,
    position: int,
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite")
    qtbot.addWidget(window)
    window.show()
    slider = window.position
    slider.setValue(position)

    for theme, scheme in (
        ("native", "auto"),
        ("stock", "dark"),
        ("stock", "light"),
        ("native", "dark"),
        ("native", "light"),
        ("native", "auto"),
    ):
        settings.update({"general/theme": theme, "general/appearance": scheme})
        window.controller._store_profile("Playback layout")
        window.controller.execute("load_profile")

        assert appearance.theme == theme and appearance.color_scheme == scheme

        for width, height in ((1050, 580), (1600, 900), (1269, 616)):
            window.resize(width, height)
            window.cover_toggle.click()
            qapp.processEvents()
            # Force painting as well as layout: the native macOS regression can
            # leave the drawn track short even when the widget geometry is right.
            image = slider.grab().toImage()
            option = QStyleOptionSlider()
            slider.initStyleOption(option)
            style = slider.style()
            groove = style.subControlRect(
                QStyle.ComplexControl.CC_Slider,
                option,
                QStyle.SubControl.SC_SliderGroove,
                slider,
            )
            handle = style.subControlRect(
                QStyle.ComplexControl.CC_Slider,
                option,
                QStyle.SubControl.SC_SliderHandle,
                slider,
            )

            assert not slider.isEnabled() and slider.value() == position
            assert groove.left() <= handle.width()
            assert groove.right() >= slider.width() - handle.width() - 1
            assert 0 <= handle.left() <= handle.right() < slider.width()
            expected_center = handle.width() // 2 + round(
                (slider.width() - handle.width()) * position / slider.maximum()
            )
            assert abs(handle.center().x() - expected_center) <= 2

            # The far end of the track must actually be painted, not just
            # reported correctly by the style's geometry queries.
            x = image.width() * 3 // 4
            y = round(groove.center().y() * image.devicePixelRatio())
            assert image.pixelColor(x, y) != image.pixelColor(x, 0)

            slider_top = slider.mapTo(window, QPoint()).y()
            table_bottom = window.table.mapTo(
                window, window.table.rect().bottomLeft()
            ).y()
            profiles_top = window.profiles.mapTo(window, QPoint()).y()

            assert table_bottom < slider_top
            assert slider_top + slider.height() <= profiles_top
