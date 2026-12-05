"""The extraction progress window closes itself when a run ends, as EAC's does;
these helpers observe it while it is open."""

from PySide6.QtCore import QModelIndex

from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


def status_lines(dialog: EngineExtractionDialog) -> list[str]:
    """A list that fills with the window's status lines as they are added.

    Call it before the run ends; the list outlives the window.
    """
    lines = [dialog.status.item(row).text() for row in range(dialog.status.count())]
    model = dialog.status.model()

    def added(_parent: QModelIndex, first: int, last: int) -> None:
        for row in range(first, last + 1):
            lines.append(str(model.index(row, 0).data()))

    model.rowsInserted.connect(added)
    return lines
