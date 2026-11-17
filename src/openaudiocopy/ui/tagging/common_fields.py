"""The familiar tag form, with separate access to repeated or multiline values."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLineEdit, QToolButton, QWidget


class CommonTagFields(QWidget):
    edited = Signal(str, str)
    editing_finished = Signal()
    values_requested = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, QLineEdit] = {}
        self.value_buttons: dict[str, QToolButton] = {}
        layout = QFormLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        for name, label in (
            ("TITLE", "Title"),
            ("ARTIST", "Artist"),
            ("ALBUM", "Album"),
            ("COMMENT", "Comment"),
            ("DATE", "Date"),
            ("GENRE", "Genre"),
            ("TRACKNUMBER", "Track number"),
        ):
            field = QLineEdit()
            field.setAccessibleName(label)
            field.textEdited.connect(
                lambda text, name=name: self.edited.emit(name, text)
            )
            field.editingFinished.connect(self.editing_finished.emit)
            values = QToolButton()
            values.setText("…")
            values.setToolTip(f"Edit all {label.lower()} values")
            values.setAccessibleName(f"Edit all {label.lower()} values")
            values.clicked.connect(
                lambda _checked=False, name=name: self.values_requested.emit(name)
            )
            row = QHBoxLayout()
            row.addWidget(field, 1)
            row.addWidget(values)
            layout.addRow(label, row)
            self.fields[name] = field
            self.value_buttons[name] = values

    def show_values(self, selected: tuple[tuple[tuple[str, str], ...], ...]) -> None:
        for name, field in self.fields.items():
            values = [
                tuple(value for key, value in tags if key == name) for tags in selected
            ]
            same = bool(values) and all(value == values[0] for value in values)
            complex_value = any(
                len(value) > 1 or any("\n" in text or "\r" in text for text in value)
                for value in values
            )
            field.setReadOnly(complex_value)
            if same and not complex_value:
                field.setText(values[0][0] if values[0] else "")
                field.setPlaceholderText("")
            else:
                field.clear()
                field.setPlaceholderText(
                    "Edit individual values…" if complex_value else "Values differ"
                )
            field.setEnabled(bool(selected))
            self.value_buttons[name].setEnabled(bool(selected))
