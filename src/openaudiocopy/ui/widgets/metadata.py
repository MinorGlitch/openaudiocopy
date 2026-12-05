"""The compact metadata form above EAC's track list, expressed as Qt layouts."""

from PySide6.QtCore import Signal
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import QComboBox, QGridLayout, QLabel, QLineEdit, QWidget

from openaudiocopy.library.catalogs import GENRES
from openaudiocopy.library.repository import NameSuggestions
from openaudiocopy.ui.state import Disc
from openaudiocopy.ui.widgets.name_completion import name_completer, set_names

FIELDS = (
    ("title", "CD Title"),
    ("artist", "CD Artist"),
    ("performer", "CD Performer"),
    ("year", "Year"),
    ("genre", "Genre"),
    ("composer", "CD Composer"),
    ("comment", "Comment"),
)
# EAC's tooltips; OAC adds those EAC leaves without one.
TOOLTIPS = {
    "title": "Album Title",
    "artist": "Album Artist",
    "performer": "Album Performer",
    "year": "Production Year Of Album",
    "genre": "Album MP3 Genre",
    "composer": "Album Composer",
    "comment": "Album Comment",
}
# Fields that suggest artist or composer names while typing, as in EAC.
ARTIST_FIELDS = ("artist", "performer")
COMPOSER_FIELDS = ("composer",)


class MetadataForm(QWidget):
    edited = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.fields: dict[str, QLineEdit | QComboBox] = {}
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        positions = ((0, 0), (1, 0), (2, 0), (0, 2), (1, 2), (0, 4), (1, 4))

        for (name, label), (row, col) in zip(FIELDS, positions, strict=True):
            if name == "genre":
                field = QComboBox()
                field.setEditable(True)
                field.addItems(["", *GENRES])
                field.currentTextChanged.connect(lambda _text: self.edited.emit())
            else:
                field = QLineEdit()
                field.setMaxLength(4 if name == "year" else 8192)

                if name == "year":
                    field.setValidator(QIntValidator(0, 9999, field))

                field.textEdited.connect(lambda _text: self.edited.emit())

            field.setObjectName(f"metadata_{name}")
            field.setAccessibleName(label)
            field.setToolTip(TOOLTIPS[name])
            if isinstance(field, QLineEdit) and name in (
                *ARTIST_FIELDS,
                *COMPOSER_FIELDS,
            ):
                field.setCompleter(name_completer((), field))
            field.setMinimumWidth(70)

            caption = QLabel(label)
            caption.setBuddy(field)
            grid.addWidget(caption, row, col)
            grid.addWidget(field, row, col + 1)
            self.fields[name] = field

        for col in (1, 3, 5):
            grid.setColumnStretch(col, 1)

        grid.setRowStretch(3, 1)

    def set_suggestions(self, names: NameSuggestions) -> None:
        for name, field in self.fields.items():
            completer = field.completer() if isinstance(field, QLineEdit) else None
            if completer is None:
                continue
            artists = name in ARTIST_FIELDS
            set_names(completer, names.artists if artists else names.composers)

    def set_disc(self, disc: Disc) -> None:
        for name, field in self.fields.items():
            field.blockSignals(True)

            if isinstance(field, QComboBox):
                field.setCurrentText(getattr(disc, name))
            else:
                field.setText(getattr(disc, name))
                field.setCursorPosition(0)

            field.blockSignals(False)

        self.setEnabled(bool(disc.tracks))

    def update_disc(self, disc: Disc) -> None:
        for name, field in self.fields.items():
            value = (
                field.currentText() if isinstance(field, QComboBox) else field.text()
            )
            setattr(disc, name, value)
