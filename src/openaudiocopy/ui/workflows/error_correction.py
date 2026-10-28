"""Display the current and completed rounds of recovery reads.

Each row holds 16 acquisitions; the native budget determines the row count.
Completed rounds remain dimly marked after active rereading stops. Ordinary
comparison reads never light the indicator.
"""

from PySide6.QtCore import QRectF, QSize
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import QWidget

from openaudiocopy.core.models.recovery import (
    RECOVERY_ROUND,
    RecoveryPhase,
    RecoveryProgress,
    RecoveryQuality,
)


class ErrorCorrectionIndicator(QWidget):
    COLUMNS = RECOVERY_ROUND

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        quality: RecoveryQuality = RecoveryQuality.MEDIUM,
    ) -> None:
        super().__init__(parent)

        self._rows = quality.attempts // self.COLUMNS
        self._lit_cells = 0
        self._completed_rows = 0
        self.setFixedSize(self.sizeHint())
        self.setAccessibleName("Error correction indicator")
        self.set_recovery(None)

    def sizeHint(self) -> QSize:
        return QSize(82, 2 + self._rows * 5)

    @property
    def rows(self) -> int:
        return self._rows

    @property
    def lit_cells(self) -> int:
        return self._lit_cells

    @property
    def completed_rows(self) -> int:
        return self._completed_rows

    def set_recovery(self, progress: RecoveryProgress | None) -> None:
        if progress is not None and progress.phase != RecoveryPhase.CHECKING:
            self._completed_rows = max(
                self._completed_rows,
                min(self._rows, progress.attempt // self.COLUMNS),
            )

        if progress is None or progress.phase != RecoveryPhase.REREADING:
            self._lit_cells = 0
            description = "No rereading in progress"
        else:
            self._lit_cells = min(self.COLUMNS * self._rows, progress.attempt)
            description = (
                f"Read attempt {progress.attempt} of {progress.limit}; "
                f"{progress.unresolved_frames} sample frames awaiting agreement"
            )

        if self._completed_rows:
            description += (
                f"; deepest recovery reached {self._completed_rows} complete "
                "16-read rounds"
            )

        self.setAccessibleDescription(description)
        self.setToolTip(description)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#141414"))
        cell_width = (self.width() - 2) / self.COLUMNS
        cell_height = (self.height() - 2) / self._rows

        for row in range(self._rows):
            for column in range(self.COLUMNS):
                index = row * self.COLUMNS + column
                if index < self._lit_cells:
                    color = QColor("#ed1818")
                elif row < self._completed_rows:
                    color = QColor("#9c1111")
                else:
                    color = QColor("#570000")

                rectangle = QRectF(
                    1 + column * cell_width,
                    1 + row * cell_height,
                    cell_width - 1,
                    cell_height - 1,
                )
                painter.fillRect(rectangle, color)

        painter.end()
