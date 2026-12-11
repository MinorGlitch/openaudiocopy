"""Application appearance: native controls or the stock Fusion theme."""

from typing import cast

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QProxyStyle, QStyle, QStyleOption, QWidget

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.availability import refresh_marker_palette
from openaudiocopy.ui.beginner import beginner_menus
from openaudiocopy.ui.shortcuts import shortcut_bindings


class _MacItemCheckStyle(QProxyStyle):
    """Correct Qt 6.12's native item-checkbox origin without replacing its drawing."""

    def drawPrimitive(
        self,
        element: QStyle.PrimitiveElement,
        option: QStyleOption,
        painter: QPainter,
        widget: QWidget | None = None,
    ) -> None:
        if element != QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck:
            super().drawPrimitive(element, option, painter, widget)
            return

        local = QStyleOption(option)
        # PySide6 6.12 stubs incorrectly type this public field as EllipsisType.
        rect = cast(QRect, local.rect)

        painter.save()
        painter.translate(rect.topLeft())
        rect.moveTopLeft(QPoint())
        super().drawPrimitive(element, local, painter, widget)
        painter.restore()


def stock_palette(*, dark: bool) -> QPalette:
    """Define every stock-theme surface and its disabled/selection contrast."""
    colors = {
        QPalette.ColorRole.Window: ("#f1f2ef", "#222823"),
        QPalette.ColorRole.WindowText: ("#20251f", "#e5ece6"),
        QPalette.ColorRole.Base: ("#ffffff", "#171d19"),
        QPalette.ColorRole.AlternateBase: ("#f0f3ee", "#222c25"),
        QPalette.ColorRole.Text: ("#20251f", "#e5ece6"),
        QPalette.ColorRole.Button: ("#e9ece7", "#303932"),
        QPalette.ColorRole.ButtonText: ("#20251f", "#e5ece6"),
        QPalette.ColorRole.Light: ("#ffffff", "#48564b"),
        QPalette.ColorRole.Midlight: ("#f5f7f2", "#39453c"),
        QPalette.ColorRole.Mid: ("#b9c1b6", "#46534a"),
        QPalette.ColorRole.Dark: ("#929d90", "#111712"),
        QPalette.ColorRole.Shadow: ("#657063", "#080c09"),
        QPalette.ColorRole.BrightText: ("#ffffff", "#ffffff"),
        QPalette.ColorRole.Highlight: ("#c2d9c8", "#375c48"),
        QPalette.ColorRole.HighlightedText: ("#142219", "#f4faf5"),
        QPalette.ColorRole.Accent: ("#4f7866", "#7bb89c"),
        QPalette.ColorRole.Link: ("#296e59", "#8bceb0"),
        QPalette.ColorRole.LinkVisited: ("#68507b", "#c3a7dc"),
        QPalette.ColorRole.ToolTipBase: ("#ffffed", "#303932"),
        QPalette.ColorRole.ToolTipText: ("#20251f", "#e5ece6"),
        QPalette.ColorRole.PlaceholderText: ("#6e786a", "#9aa79c"),
    }

    palette = QPalette()

    for role, variants in colors.items():
        palette.setColor(role, QColor(variants[int(dark)]))

    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(
            QPalette.ColorGroup.Disabled,
            role,
            QColor("#829086" if dark else "#788173"),
        )

    return palette


def _refresh_markers(palette: QPalette) -> None:
    del palette

    for widget in QApplication.allWidgets():
        if widget.property("unimplemented") is not None:
            refresh_marker_palette(widget)


class ThemeController(QObject):
    """Own application styling and follow system appearance in Auto mode."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)

        self.app = app
        self.native_style = app.style().objectName()
        self.theme = ""
        self.color_scheme = "auto"

        app.paletteChanged.connect(_refresh_markers)
        app.styleHints().colorSchemeChanged.connect(self._scheme_changed)

    def apply(self, theme: str, color_scheme: str) -> None:
        schemes = {
            "auto": Qt.ColorScheme.Unknown,
            "light": Qt.ColorScheme.Light,
            "dark": Qt.ColorScheme.Dark,
        }

        if theme not in ("native", "stock") or color_scheme not in schemes:
            raise ValueError("Unknown application appearance")

        previous_theme = self.theme
        self.theme, self.color_scheme = theme, color_scheme
        self.app.styleHints().setColorScheme(schemes[color_scheme])

        if theme != previous_theme:
            if theme == "native" and self.native_style == "macos":
                style = _MacItemCheckStyle("macos")
                style.setObjectName("macos")
                self.app.setStyle(style)
            else:
                self.app.setStyle("Fusion" if theme == "stock" else self.native_style)

        self._apply_palette()

    def _scheme_changed(self, scheme: Qt.ColorScheme) -> None:
        del scheme
        # Qt installs the new system palette after emitting colorSchemeChanged.
        QTimer.singleShot(0, self._apply_palette)

    def _apply_palette(self) -> None:
        if self.theme == "stock":
            dark = self.color_scheme == "dark" or (
                self.color_scheme == "auto"
                and self.app.styleHints().colorScheme() == Qt.ColorScheme.Dark
            )
            self.app.setPalette(stock_palette(dark=dark))
        elif self.theme == "native":
            # An unresolved palette clears custom colors and resumes platform updates.
            self.app.setPalette(QPalette())


def apply_theme(
    app: QApplication, *, theme: str = "native", color_scheme: str = "auto"
) -> None:
    controller = app.findChild(ThemeController)

    if controller is None:
        controller = ThemeController(app)

    controller.apply(theme, color_scheme)


def apply_preferences(settings: Preferences) -> None:
    app = QApplication.instance()

    if isinstance(app, QApplication):
        apply_theme(
            app,
            theme=str(settings.get("general/theme")),
            color_scheme=str(settings.get("general/appearance")),
        )
        shortcut_bindings().refresh(settings.get)
        beginner_menus().refresh(settings.get)
