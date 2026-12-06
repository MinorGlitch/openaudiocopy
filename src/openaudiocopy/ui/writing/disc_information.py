"""The CD Layout Editor's CD-R information and capacity test result windows,
laid out as in EAC."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.writing.devices import (
    OVERBURN_MARGIN,
    CapacityTest,
    WritableMedia,
)
from openaudiocopy.core.writing.disc_types import MAX_NAME, DiscType, find_disc_type

from .dialogs import cd_time

UNKNOWN = "Unknown"
# The capacity printed on discs counts 2048-byte data sectors: 80 minutes
# is "700 MB".
DATA_SECTOR_BYTES = 2048
# OAC records every disc in one session-at-once pass, cue sheet first.
WRITE_STRATEGY = "Session-at-once (disc-at-once)"


def disc_time(sectors: int | None) -> str:
    """A length as EAC shows space on a disc: time and sectors."""
    if sectors is None:
        return UNKNOWN
    return f"{cd_time(sectors)}  ({sectors:,} sectors)"


def megabytes(sectors: int) -> str:
    return f"{sectors * DATA_SECTOR_BYTES / 1024**2:,.1f}"


def _value(text: str) -> QLabel:
    label = QLabel(text or UNKNOWN)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _close_buttons(dialog: QDialog) -> QDialogButtonBox:
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.rejected.connect(dialog.reject)
    return buttons


class CdrInformationDialog(QDialog):
    """Display CD-R Information, with EAC's fields first."""

    def __init__(
        self,
        media: WritableMedia,
        parent: QWidget | None = None,
        *,
        saved: DiscType | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("CD-R Information")
        self.setMinimumWidth(460)

        details = media.details
        content = details.disc_type
        if details.status is not None and details.status.value == "Empty":
            content = "Empty"
        self.values: dict[str, str] = {
            "Used space :": disc_time(details.used),
            "Free space :": disc_time(media.free),
            "Capacity :": disc_time(media.capacity or None),
            "Content type :": content,
            "CD status :": details.status.value if details.status else "",
            "CD manufacturer :": details.manufacturer,
            "Write strategy :": WRITE_STRATEGY,
            # OAC additions.
            "Media identifier :": saved.name if saved else "",
            "ATIP lead-in :": details.atip_lead_in,
            "Disc :": media.kind,
            "Erasable :": "Yes" if media.erasable else "No",
            "Recorder :": media.recorder.name,
        }

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        for row, (name, value) in enumerate(self.values.items()):
            grid.addWidget(QLabel(name), row, 0)
            grid.addWidget(_value(value), row, 1)
        grid.setColumnStretch(1, 1)

        layout = QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addWidget(_close_buttons(self))


class CapacityDialog(QDialog):
    """CD-R Capacity: nominal and overburn capacity, who made the disc, and a
    name to save this kind of disc under, as in EAC."""

    def __init__(
        self,
        test: CapacityTest,
        media: WritableMedia,
        saved_types: tuple[DiscType, ...] = (),
        *,
        can_save: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("CD-R Capacity")
        self.setMinimumWidth(480)
        self.test = test
        self.media = media
        details = media.details
        self.saved = find_disc_type(
            saved_types, test.nominal, details.atip_lead_in, details.manufacturer
        )

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        for column, unit in enumerate((" min", " sectors", " MB"), 1):
            heading = QLabel(unit.strip())
            heading.setAlignment(Qt.AlignmentFlag.AlignRight)
            grid.addWidget(heading, 0, column)

        capacities = [
            ("Nominal capacity :", test.nominal),
            ("Overburn capacity :", test.overburn),
        ]
        if self.saved is not None:
            capacities.append(("Saved overburn capacity :", self.saved.overburn))
        self.rows: dict[str, tuple[str, str, str]] = {}
        for row, (name, sectors) in enumerate(capacities, 1):
            values = ("-", "-", "-")
            if sectors is not None:
                values = (cd_time(sectors), f"{sectors:,}", megabytes(sectors))
            self.rows[name] = values
            grid.addWidget(QLabel(name), row, 0)
            for column, value in enumerate(values, 1):
                label = _value(value)
                label.setAlignment(Qt.AlignmentFlag.AlignRight)
                grid.addWidget(label, row, column)

        # A name for this kind of disc, offering names saved for discs of
        # the same nominal capacity.
        self.identifier = QComboBox()
        self.identifier.setEditable(True)
        self.identifier.setAccessibleName("Media identifier")
        names = dict.fromkeys(
            disc_type.name
            for disc_type in saved_types
            if disc_type.nominal == test.nominal
        )
        self.identifier.addItems(list(names))
        line = self.identifier.lineEdit()
        assert line is not None
        line.setMaxLength(MAX_NAME)
        self.identifier.setCurrentText(self.saved.name if self.saved else "")

        row = len(capacities) + 1
        for offset, (name, widget) in enumerate(
            (
                ("Manufacturer :", _value(details.manufacturer)),
                ("ATIP lead-in :", _value(details.atip_lead_in)),
                ("Media identifier :", self.identifier),
            )
        ):
            grid.addWidget(QLabel(name), row + offset, 0)
            grid.addWidget(widget, row + offset, 1, 1, 3)

        self.note = QLabel(capacity_note(test))
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.save = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        assert self.save is not None
        self.save.setToolTip("Save this kind of disc under the media identifier.")
        self.can_save = can_save and test.can_save
        if not test.can_save:
            self.save.setToolTip(
                "Only a result at or above the nominal capacity can be saved."
            )

        layout = QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addWidget(self.note)
        layout.addWidget(self.buttons)

        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.identifier.currentTextChanged.connect(self._update)
        self._update()

    def _update(self) -> None:
        assert self.save is not None
        self.save.setEnabled(
            self.can_save and bool(self.identifier.currentText().strip())
        )

    def disc_type(self) -> DiscType:
        """This kind of disc under the entered name, for saving."""
        overburn = self.test.overburn
        assert overburn is not None
        return DiscType(
            name=self.identifier.currentText().strip(),
            manufacturer=self.media.details.manufacturer,
            nominal=self.test.nominal,
            overburn=overburn,
            atip_lead_in=self.media.details.atip_lead_in,
        )


def capacity_note(test: CapacityTest) -> str:
    """What the simulated write showed, in a sentence."""
    margin = cd_time(OVERBURN_MARGIN)
    if test.completed:
        return (
            f"The recorder accepted the whole {cd_time(test.tested)} test. The "
            f"overburn capacity keeps {margin} in hand below that."
        )
    if test.overburn is not None:
        return (
            f"The recorder stopped accepting the test at {cd_time(test.reached)}. "
            f"The overburn capacity keeps {margin} in hand below that, as EAC does."
        )
    return (
        "The recorder refused to simulate writing past the nominal capacity, so "
        "the overburn capacity could not be measured."
    )
