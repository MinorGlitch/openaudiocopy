"""Playback position control with stable geometry through appearance changes."""

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QSlider, QStyleFactory, QWidget


class PlaybackSlider(QSlider):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)

        if sys.platform == "darwin":
            # Qt 6.12's disabled macOS slider retains stale native track geometry.
            # Use one style for both painting and geometry, retaining the app's
            # palette. Owning it here also survives application style replacement.
            style = QStyleFactory.create("Fusion")
            assert style is not None
            style.setParent(self)
            self.setStyle(style)

        self.setAccessibleName("Playback position")
        self.setRange(0, 1000)
        self.setSingleStep(25)
        self.setPageStep(750)
        self.setEnabled(False)
        self.setToolTip("Playback position")
