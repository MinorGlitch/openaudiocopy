"""Cover preview and album numbering in the right-hand column."""

from pathlib import Path

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QFrame,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.track_numbering import MAX_FIRST_TRACK
from openaudiocopy.ui.state import Disc


class CoverPanel(QWidget):
    numbering_changed = Signal(str)
    # EAC's cover menu: Save Cover Image To File and Get New Image From
    # Metadata Provider, which need the window's settings and services.
    save_requested = Signal()
    search_requested = Signal()

    def __init__(self) -> None:
        super().__init__()

        self.setObjectName("coverPanel")
        self.setFixedWidth(236)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(7)
        layout.addWidget(QLabel("CD cover"))

        self.picture = QLabel()
        self.picture.setObjectName("coverImage")
        self.picture.setAccessibleName("CD cover image")
        self.picture.setFixedSize(224, 224)
        # A sunken bevel loses two edges against the native dark background.
        self.picture.setFrameStyle(QFrame.Shape.Box | QFrame.Shadow.Plain)
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.picture.customContextMenuRequested.connect(self._menu)
        layout.addWidget(self.picture)

        self.dimensions = QLabel("-")
        self.file_size = QLabel("-")

        image_details = QFormLayout()
        image_details.setContentsMargins(0, 0, 0, 0)
        image_details.addRow("Image dimensions :", self.dimensions)
        image_details.addRow("Image size :", self.file_size)
        layout.addLayout(image_details)
        layout.addSpacing(15)

        self.first_track = QSpinBox()
        self.first_track.setRange(1, MAX_FIRST_TRACK)
        self.first_track.setAccessibleName("First track number")

        self.continue_number = QPushButton("Continue from last track number")
        self.continue_number.setEnabled(False)

        self.disc_count = QSpinBox()
        self.disc_count.setRange(0, 65535)
        self.disc_count.setSpecialValueText("Unknown")
        self.disc_count.setAccessibleName("Number of CDs")

        self.disc_number = QSpinBox()
        self.disc_number.setRange(0, 65535)
        self.disc_number.setSpecialValueText("Unknown")
        self.disc_number.setAccessibleName("CD Number")

        top = QFormLayout()
        top.addRow("First track number :", self.first_track)
        layout.addLayout(top)
        layout.addWidget(self.continue_number)
        layout.addStretch()

        bottom = QFormLayout()
        bottom.addRow("Number Of CDs", self.disc_count)
        bottom.addRow("CD Number", self.disc_number)
        layout.addLayout(bottom)
        self.first_track.valueChanged.connect(
            lambda _value: self.numbering_changed.emit("track_number_start")
        )
        self.disc_number.valueChanged.connect(
            lambda _value: self.numbering_changed.emit("disc_number")
        )
        self.disc_count.valueChanged.connect(
            lambda count: self.disc_number.setMaximum(count or 65535)
        )
        self.disc_count.valueChanged.connect(
            lambda _value: self.numbering_changed.emit("disc_count")
        )
        for name, spin in (
            ("track_number_start", self.first_track),
            ("disc_number", self.disc_number),
            ("disc_count", self.disc_count),
        ):
            editor = spin.lineEdit()
            assert editor is not None
            editor.textEdited.connect(
                lambda _text, field=name: self.numbering_changed.emit(field)
            )

    def set_disc(self, disc: Disc) -> None:
        for spin in (self.first_track, self.disc_count, self.disc_number):
            spin.blockSignals(True)

        self.first_track.setValue(disc.first_track)
        self.disc_count.setValue(disc.disc_count or 0)
        self.disc_number.setMaximum(disc.disc_count or 65535)
        self.disc_number.setValue(disc.disc_number or 0)

        for spin in (self.first_track, self.disc_count, self.disc_number):
            spin.blockSignals(False)

        self.clear_cover()
        self.setEnabled(bool(disc.tracks))

    def load_cover(self, path: Path) -> bool:
        try:
            return self.set_cover(path.read_bytes())
        except OSError:
            return False

    def set_cover(self, data: bytes) -> bool:
        pixmap = QPixmap()
        pixmap.loadFromData(data)

        if pixmap.isNull():
            return False
        self.data = data

        self.picture.setPixmap(
            pixmap.scaled(
                220,
                220,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        self.dimensions.setText(f"{pixmap.width()} × {pixmap.height()}")
        self.file_size.setText(f"{len(data) / 1024:.1f} KB")

        return True

    def clear_cover(self) -> None:
        self.data = b""
        self.picture.clear()
        self.dimensions.setText("-")
        self.file_size.setText("-")

    def cover_menu(self) -> QMenu:
        """EAC's three entries, after OAC's Load cover from file."""
        menu = QMenu(self)
        menu.addAction("Load cover from file...", self._choose_cover)
        menu.addSeparator()
        remove = menu.addAction("&Remove Cover Image", self.clear_cover)
        save = menu.addAction("&Save Cover Image To File", self.save_requested.emit)
        menu.addAction(
            "Get &New Image From Metadata Provider", self.search_requested.emit
        )
        for action in (remove, save):
            action.setEnabled(bool(self.data))
        return menu

    def _menu(self, position: QPoint) -> None:
        menu = self.cover_menu()
        menu.exec(self.picture.mapToGlobal(position))
        menu.deleteLater()

    def _choose_cover(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Load CD cover",
            "",
            "Images (*.png *.jpg *.jpeg)",
        )

        if path:
            self.load_cover(Path(path))
