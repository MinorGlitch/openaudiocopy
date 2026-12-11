"""Small Qt form helpers shared by the handwritten option pages."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.preferences.beginner import BEGINNER_MODE
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.preferences.model import SettingsSource
from openaudiocopy.preferences.schema import FIELDS
from openaudiocopy.ui.availability import (
    IMPLEMENTED_SETTINGS,
    SETTINGS_PENDING,
    mark_unimplemented,
)
from openaudiocopy.ui.storage import default_directory, preference_directory


@dataclass(frozen=True)
class Binding:
    key: str
    read: Callable[[], SettingValue]


class SettingsPage(QWidget):
    """Read edited values when the user saves, not on each keystroke."""

    def __init__(self, settings: SettingsSource, prefix: str) -> None:
        super().__init__()

        self.settings = settings
        self.prefix = prefix
        self.bindings: list[Binding] = []
        self.controls: dict[str, QWidget] = {}

        self.content = QVBoxLayout(self)
        self.content.setContentsMargins(32, 25, 32, 24)
        self.content.setSpacing(9)

    @property
    def beginner(self) -> bool:
        """Whether beginner mode was on when the page was opened."""
        return bool(self.settings.get(BEGINNER_MODE))

    def advanced(self, *widgets: QWidget) -> None:
        """Hide options that beginner mode leaves out.

        Their values stay bound, so OK saves them unchanged.
        """
        if not self.beginner:
            return

        for widget in widgets:
            widget.hide()

    def _key(self, key: str) -> str:
        return f"{self.prefix}/{key}"

    def _register(
        self, key: str, widget: QWidget, read: Callable[[], SettingValue]
    ) -> None:
        widget.setObjectName(key)
        self.controls[key] = widget
        self.bindings.append(Binding(self._key(key), read))

        mark_unimplemented(
            widget,
            "" if self._key(key) in IMPLEMENTED_SETTINGS else SETTINGS_PENDING,
        )

    def boolean(self, key: str, default: bool) -> bool:
        value = self.settings.get(self._key(key))
        if not isinstance(value, bool):
            raise TypeError(f"Expected Boolean preference: {key}")

        return value

    def text(self, key: str, default: str) -> str:
        value = self.settings.get(self._key(key))
        if not isinstance(value, str):
            raise TypeError(f"Expected text preference: {key}")

        return value

    def label(self, text: str, *, indent: int = 0) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)

        self.content.addWidget(label)

        if indent:
            indented(self, label, indent)

        return label

    def check(self, key: str, text: str, default: bool = False) -> QCheckBox:
        control = QCheckBox(text)
        control.setChecked(self.boolean(key, default))

        self._register(key, control, control.isChecked)
        self.content.addWidget(control)

        return control

    def field(
        self,
        key: str,
        default: str = "",
        *,
        readonly: bool = False,
        serialize: Callable[[str], str] | None = None,
    ) -> QLineEdit:
        control = QLineEdit(self.text(key, default))
        control.setReadOnly(readonly)

        self._register(
            key,
            control,
            lambda: serialize(control.text()) if serialize else control.text(),
        )

        return control

    def directory(self, key: str) -> QLineEdit:
        full_key = self._key(key)
        default = str(default_directory(full_key))
        control = self.field(
            key,
            serialize=lambda value: "" if value == default else value,
        )
        control.setText(str(preference_directory(self.settings, full_key)))
        return control

    def choice(self, key: str, options: Sequence[str], default: str) -> QComboBox:
        control = QComboBox()
        control.addItems(list(options))

        choices = FIELDS[self._key(key)].choices
        if len(choices) != len(options):
            raise ValueError(f"UI choices differ from the preference schema: {key}")

        control.setCurrentIndex(choices.index(self.text(key, default)))
        self._register(key, control, lambda: choices[control.currentIndex()])

        return control

    def valued_choice(self, key: str, options: Sequence[tuple[str, int]]) -> QComboBox:
        """A choice that saves each option's number, which the list must hold."""
        control = QComboBox()
        for label, value in options:
            control.addItem(label, value)

        saved = self.settings.get(self._key(key))
        if type(saved) is not int:
            raise TypeError(f"Expected integer preference: {key}")
        index = control.findData(saved)
        if index < 0:
            raise ValueError(f"The saved value is not among the choices: {key}")

        control.setCurrentIndex(index)
        self._register(key, control, control.currentData)

        return control

    def number(
        self, key: str, default: int, minimum: int = 0, maximum: int = 9999
    ) -> QSpinBox:
        control = QSpinBox()
        control.setRange(minimum, maximum)
        control.setMaximumWidth(100)

        value = self.settings.get(self._key(key))
        if type(value) is not int:
            raise TypeError(f"Expected integer preference: {key}")

        control.setValue(value)
        self._register(key, control, control.value)

        return control

    def percentage(self, key: str, default: int) -> QSpinBox:
        control = self.number(key, default, 0, 100)
        control.setSuffix(" %")
        return control

    def row(self, *items: QWidget | str, indent: int = 0) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(indent, 0, 0, 0)
        layout.setSpacing(8)

        expands = False

        for index, item in enumerate(items):
            if isinstance(item, str):
                label = QLabel(item)
                trailing = index == len(items) - 1
                label.setWordWrap(trailing)
                layout.addWidget(label, int(trailing))
                expands |= trailing
            else:
                grows = isinstance(item, (QLineEdit, QComboBox, QLabel))
                layout.addWidget(item, int(grows))
                expands |= grows

        if not expands:
            layout.addStretch(1)

        self.content.addWidget(row)
        return row

    def spacer(self, height: int) -> QWidget:
        """Fixed space between groups that can be hidden with them."""
        space = QWidget()
        space.setFixedHeight(max(0, height - self.content.spacing()))
        self.content.addWidget(space)
        return space

    def indent_after(self, control: QWidget, amount: int = 24) -> None:
        """Nest the following options beneath their controlling checkbox/radio."""
        start = self.content.indexOf(control) + 1
        if start == 0:
            raise ValueError("The controlling option must be on this page")

        group = QWidget()
        layout = QVBoxLayout(group)
        layout.setContentsMargins(amount, 0, 0, 0)
        layout.setSpacing(self.content.spacing())

        while self.content.count() > start:
            item = self.content.takeAt(start)

            if item is not None:
                widget = item.widget()

                if widget is not None:
                    layout.addWidget(widget)
                else:
                    layout.addItem(item)

        self.content.addWidget(group)

    def form(self, *rows: tuple[str, QWidget], indent: int = 0) -> QWidget:
        """Align labels and fields as a group, wrapping whole rows when necessary."""
        group = QWidget()
        layout = QFormLayout(group)
        layout.setContentsMargins(indent, 0, 0, 0)
        layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)

        for label, field in rows:
            self.content.removeWidget(field)
            layout.addRow(label, field)

        self.content.addWidget(group)
        return group

    def radio(
        self,
        group: QButtonGroup,
        key: str,
        text: str,
        value: int,
        selected: int,
    ) -> QRadioButton:
        control = QRadioButton(text)
        group.addButton(control, value)
        control.setChecked(value == selected)
        control.setObjectName(key)

        self.controls[key] = control
        key = group.property("settingKey")
        mark_unimplemented(
            control, "" if key in IMPLEMENTED_SETTINGS else SETTINGS_PENDING
        )
        self.content.addWidget(control)

        return control

    def radio_group(self, key: str, default: int) -> tuple[QButtonGroup, int]:
        group = QButtonGroup(self)
        group.setProperty("settingKey", self._key(key))
        choices = FIELDS[self._key(key)].choices
        selected = choices.index(self.text(key, ""))

        def read() -> SettingValue:
            selected = group.checkedId()
            if selected < 0:
                raise ValueError(f"Choose a supported option for {key}")
            return choices[selected]

        self.bindings.append(Binding(self._key(key), read))
        return group, selected

    def backend_button(self, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setEnabled(False)
        button.setToolTip(
            "Available when the audio core and device integration are implemented."
        )
        mark_unimplemented(button, "Not implemented: this action has no backend yet.")

        return button

    def browse(self, target: QLineEdit, *, directory: bool = False) -> QPushButton:
        button = QPushButton("Browse...")

        def choose() -> None:
            if directory:
                path = QFileDialog.getExistingDirectory(
                    self, "Select directory", target.text()
                )
            else:
                path, _ = QFileDialog.getOpenFileName(
                    self, "Select encoder", target.text()
                )

            if path:
                target.setText(path)

        button.clicked.connect(choose)
        return button

    def finish(self) -> SettingsPage:
        self.content.addStretch(1)
        return self


def enabled_by(toggle: QCheckBox | QRadioButton, *controls: QWidget) -> None:
    def update(checked: bool) -> None:
        for control in controls:
            control.setEnabled(checked)

    toggle.toggled.connect(update)
    update(toggle.isChecked())


def indented(parent: SettingsPage, control: QWidget, amount: int = 24) -> None:
    """Indent an existing option without changing its position among its siblings."""
    index = parent.content.indexOf(control)
    parent.content.removeWidget(control)
    row = parent.row(control, indent=amount)

    if index >= 0:
        parent.content.removeWidget(row)
        parent.content.insertWidget(index, row)
