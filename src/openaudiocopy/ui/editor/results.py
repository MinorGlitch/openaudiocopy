"""Present detected positions without constructing an item widget for each result."""

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
)

from openaudiocopy.core.editor.effects import Pop


class PopListModel(QAbstractListModel):
    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.results: tuple[Pop, ...] = ()

    def set_results(self, results: tuple[Pop, ...]) -> None:
        self.beginResetModel()
        self.results = results
        self.endResetModel()

    def rowCount(
        self, parent: QModelIndex | QPersistentModelIndex | None = None
    ) -> int:
        return 0 if parent is not None and parent.isValid() else len(self.results)

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self.results):
            return None
        pop = self.results[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            channel = "Left" if pop.channel == 0 else "Right"
            return f"{channel} · {pop.region.start / 44100:.3f} s"
        if role == Qt.ItemDataRole.UserRole:
            return pop
        return None
