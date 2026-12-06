"""Editable disc information returned as a typed value.

Inputs never mutate the caller's disc or contact a metadata service.
"""

from dataclasses import dataclass

from PySide6.QtCore import QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.library.catalogs import GENRES


@dataclass(frozen=True)
class CDInformation:
    title: str = ""
    artist: str = ""
    year: str = ""
    genre: str = ""
    category: str = "misc"
    first_track: int = 1
    various_artists: bool = False
    upc: str = ""
    extended: str = ""


class CDInformationDialog(QDialog):
    def __init__(
        self,
        information: CDInformation | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)

        source = information or CDInformation()
        self.setWindowTitle("Edit CD Information")
        self.setMinimumWidth(470)
        self._extended = source.extended

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.title = QLineEdit(source.title)
        self.artist = QLineEdit(source.artist)
        self.title.setMaxLength(127)
        self.artist.setMaxLength(127)

        self.various_artists = QCheckBox("Various artists")
        self.various_artists.setChecked(source.various_artists)

        self.year = QLineEdit(source.year)
        self.year.setMaxLength(4)
        self.year.setValidator(
            QRegularExpressionValidator(QRegularExpression(r"\d{0,4}"), self)
        )

        self.category = QComboBox()
        self.category.addItems(
            [
                "blues",
                "classical",
                "country",
                "data",
                "folk",
                "jazz",
                "misc",
                "newage",
                "reggae",
                "rock",
                "soundtrack",
            ]
        )
        self.category.setCurrentText(source.category)

        self.genre = QComboBox()
        self.genre.setEditable(True)
        self.genre.addItems(["", *GENRES])
        self.genre.setCurrentText(source.genre)

        self.first_track = QSpinBox()
        self.first_track.setRange(1, 65535)
        self.first_track.setValue(source.first_track)

        self.upc = QLineEdit(source.upc)
        self.upc.setMaxLength(13)
        self.upc.setValidator(
            QRegularExpressionValidator(QRegularExpression(r"\d{0,13}"), self)
        )

        form.addRow("CD title", self.title)
        form.addRow("CD artist", self.artist)
        form.addRow("", self.various_artists)
        form.addRow("Year of release", self.year)
        form.addRow("General music style", self.category)
        form.addRow("Specific music style", self.genre)
        form.addRow("First track number", self.first_track)
        form.addRow("CD UPC", self.upc)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        self.extended_button = QPushButton("Extended")
        self.extended_button.clicked.connect(self.edit_extended)
        buttons.addWidget(self.extended_button)
        buttons.addStretch()

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        buttons.addWidget(self.buttons)
        layout.addLayout(buttons)

        self.edited_fields: set[str] = set()
        for key, signal in (
            ("various_artists", self.various_artists.toggled),
            ("category", self.category.currentTextChanged),
            ("first_track", self.first_track.valueChanged),
        ):
            signal.connect(lambda _value, field=key: self.edited_fields.add(field))

    @property
    def information(self) -> CDInformation:
        return CDInformation(
            title=self.title.text(),
            artist=self.artist.text(),
            year=self.year.text(),
            genre=self.genre.currentText(),
            category=self.category.currentText(),
            first_track=self.first_track.value(),
            various_artists=self.various_artists.isChecked(),
            upc=self.upc.text(),
            extended=self._extended,
        )

    def edit_extended(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Extended Information for the CD")
        dialog.resize(560, 320)

        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit(self._extended)
        layout.addWidget(editor)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._extended = editor.toPlainText()
