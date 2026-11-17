"""Sample-count input and a modeless list of detected pop positions."""

from collections.abc import Callable

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHeaderView,
    QLabel,
    QSpinBox,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .effect_controls import parameter_buttons
from .results import PopListModel


def sample_time(frames: int) -> str:
    hours, remaining = divmod(frames, 44_100 * 3600)
    minutes, remaining = divmod(remaining, 44_100 * 60)
    return f"{hours:02d}:{minutes:02d}:{remaining / 44_100:09.6f}"


class InsertSilenceDialog(QDialog):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Insert Silence")
        self.samples = QSpinBox()
        self.samples.setRange(1, 3600 * 44_100)
        self.samples.setGroupSeparatorShown(True)
        self.samples.setValue(44_100)
        self.duration = QLabel()

        form = QFormLayout()
        form.addRow("Number of silent samples", self.samples)
        form.addRow("Length of silence", self.duration)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(parameter_buttons(self, text="Insert"))

        self.samples.valueChanged.connect(self._duration_changed)
        self._duration_changed(self.samples.value())

    def _duration_changed(self, samples: int) -> None:
        self.duration.setText(sample_time(samples))


def choose_silence(parent: QWidget) -> int | None:
    dialog = InsertSilenceDialog(parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.samples.value()


class PopPositionsModel(QAbstractTableModel):
    def __init__(self, source: PopListModel, parent: QWidget) -> None:
        super().__init__(parent)
        self.source = source
        self.indices: tuple[tuple[int, ...], ...] = ((), ())
        source.modelReset.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        self.beginResetModel()
        self.indices = tuple(
            tuple(
                i for i, pop in enumerate(self.source.results) if pop.channel == channel
            )
            for channel in (0, 1)
        )
        self.endResetModel()

    def rowCount(
        self, parent: QModelIndex | QPersistentModelIndex | None = None
    ) -> int:
        return (
            0
            if parent is not None and parent.isValid()
            else max(map(len, self.indices))
        )

    def columnCount(
        self, parent: QModelIndex | QPersistentModelIndex | None = None
    ) -> int:
        return 0 if parent is not None and parent.isValid() else 2

    def source_index(self, index: QModelIndex | QPersistentModelIndex) -> int | None:
        if (
            not index.isValid()
            or index.column() not in (0, 1)
            or not 0 <= index.row() < len(self.indices[index.column()])
        ):
            return None
        return self.indices[index.column()][index.row()]

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        source_index = self.source_index(index)
        if source_index is None:
            return None
        pop = self.source.results[source_index]
        if role == Qt.ItemDataRole.DisplayRole:
            return sample_time(pop.region.start)
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"Samples {pop.region.start:,}–{pop.region.end:,}"
        return None

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
            and section in (0, 1)
        ):
            return ("Left channel", "Right channel")[section]
        return None


class PopResultsDialog(QDialog):
    def __init__(
        self,
        source: PopListModel,
        select: Callable[[int], None],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Window)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle("Pop Detection")
        self.resize(430, 380)
        self.select = select
        self.model = PopPositionsModel(source, self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.table.verticalHeader().hide()
        self.count = QLabel()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("List of detected pops"))
        layout.addWidget(self.table, 1)
        layout.addWidget(self.count)
        layout.addWidget(buttons)

        self.table.clicked.connect(self._selected)
        self.table.activated.connect(self._selected)
        source.modelReset.connect(self._count_changed)
        buttons.rejected.connect(self.reject)
        self._count_changed()

    def _selected(self, index: QModelIndex) -> None:
        number = self.model.source_index(index)
        if number is not None:
            self.select(number)

    def _count_changed(self) -> None:
        self.count.setText(f"{len(self.model.source.results)} possible pops")
