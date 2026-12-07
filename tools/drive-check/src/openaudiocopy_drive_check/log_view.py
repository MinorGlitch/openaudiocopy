"""The log pane: one block per test, with its steps indented and its result coloured.

Bench events such as drive discovery appear as muted notes between the blocks.
"""

from datetime import datetime
from html import escape

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QPlainTextEdit, QWidget

from .model import DriveTest, DriveTestResult, Status

# Status colours for a light window; a dark window gets lighter ones.
STATUS_COLORS = {
    Status.PASSED: "#2e7d32",
    Status.FAILED: "#c62828",
    Status.NOT_SUPPORTED: "#9a6700",
    Status.SKIPPED: "#6e7781",
    Status.CANCELLED: "#6e7781",
    Status.RUNNING: "#0969da",
}
INDENT = "&nbsp;" * 4


def status_color(status: Status, palette: QPalette) -> QColor | None:
    """A status colour that reads well on this palette's background."""
    color = STATUS_COLORS.get(status)
    if color is None:
        return None
    if palette.color(QPalette.ColorRole.Base).lightness() < 128:
        return QColor(color).lighter(170)
    return QColor(color)


class TestLog(QPlainTextEdit):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("log")
        self.setReadOnly(True)
        self.setMaximumBlockCount(20000)
        self.setFont(QFont("monospace"))
        # Plain text of every line, for the exported report.
        self.lines: list[str] = []

    def clear_log(self) -> None:
        """Empty the pane; the exported report starts afresh too."""
        self.clear()
        self.lines.clear()

    def note(self, message: str) -> None:
        """A bench event outside any test, shown muted."""
        self._add(
            message, f'<span style="color:{self._muted()}">{escape(message)}</span>'
        )

    def begin(self, test: DriveTest) -> None:
        """The header that opens a test's block."""
        if self.blockCount() > 1:
            self.appendHtml("&nbsp;")
        header = (
            f"<b>{escape(test.name)}</b>"
            f'<span style="color:{self._muted()}"> · {escape(test.group.value)}</span>'
        )
        self._add(f"{test.group.value}: {test.name}", header)

    def step(self, message: str) -> None:
        """A line a running test reports."""
        self._add(message, f"{INDENT}{escape(message)}")

    def result(self, record: DriveTestResult) -> None:
        """The status and result that close a test's block."""
        status = record.outcome.status
        color = status_color(status, self.palette())
        style = f' style="color:{color.name()}"' if color is not None else ""
        seconds = f" · {record.seconds:.1f} s" if record.seconds is not None else ""
        html = (
            f"{INDENT}<b{style}>{escape(status.value)}</b>"
            f"&nbsp;&nbsp;{escape(record.outcome.detail)}"
            f'<span style="color:{self._muted()}">{seconds}</span>'
        )
        self._add(f"{status.value}: {record.outcome.detail}{seconds}", html)

    def _add(self, text: str, html: str) -> None:
        time = datetime.now().strftime("%H:%M:%S")
        self.lines.append(f"{time}  {text}")
        stamp = f'<span style="color:{self._muted()}">{time}</span>&nbsp;&nbsp;'
        self.appendHtml(stamp + html)

    def _muted(self) -> str:
        return self.palette().color(QPalette.ColorRole.PlaceholderText).name()
