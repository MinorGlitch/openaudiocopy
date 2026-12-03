"""The CD Layout Editor's CD-R information and capacity test result windows,
laid out as in EAC."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.writing.devices import CapacityTest, WritableMedia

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

    def __init__(self, media: WritableMedia, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("CD Information")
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
            "Media identifier :": details.atip_lead_in,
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
    """CD-R Capacity: nominal and overburn capacity, and who made the disc."""

    def __init__(
        self,
        test: CapacityTest,
        media: WritableMedia,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("CD-R Capacity")
        self.setMinimumWidth(460)

        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        for column, unit in enumerate((" min", " sectors", " MB"), 1):
            heading = QLabel(unit.strip())
            heading.setAlignment(Qt.AlignmentFlag.AlignRight)
            grid.addWidget(heading, 0, column)

        self.rows: dict[str, tuple[str, str, str]] = {}
        for row, (name, sectors) in enumerate(
            (
                ("Nominal capacity :", test.nominal),
                ("Overburn capacity :", test.overburn),
            ),
            1,
        ):
            values = ("-", "-", "-")
            if sectors is not None:
                values = (cd_time(sectors), f"{sectors:,}", megabytes(sectors))
            self.rows[name] = values
            grid.addWidget(QLabel(name), row, 0)
            for column, value in enumerate(values, 1):
                label = _value(value)
                label.setAlignment(Qt.AlignmentFlag.AlignRight)
                grid.addWidget(label, row, column)

        details = media.details
        for row, (name, value) in enumerate(
            (
                ("Manufacturer :", details.manufacturer),
                ("Media identifier :", details.atip_lead_in),
            ),
            3,
        ):
            grid.addWidget(QLabel(name), row, 0)
            grid.addWidget(_value(value), row, 1, 1, 3)

        self.note = QLabel(capacity_note(test))
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.TextFormat.PlainText)

        layout = QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addWidget(self.note)
        layout.addWidget(_close_buttons(self))


def capacity_note(test: CapacityTest) -> str:
    """What the simulated write showed, in a sentence."""
    if test.completed:
        return (
            f"The recorder accepted the whole {cd_time(test.tested)} test, so the "
            "disc holds at least that much."
        )
    if test.overburn is not None:
        return (
            f"The recorder stopped accepting the test at {cd_time(test.reached)}, "
            f"{cd_time(test.reached - test.nominal)} past the nominal capacity."
        )
    return (
        "The recorder refused to simulate writing past the nominal capacity, so "
        "the overburn capacity could not be measured."
    )
