"""Editable track table with independent checked and highlighted track state."""

from enum import IntEnum

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    Qt,
    Signal,
)

from openaudiocopy.ui.state import Track, format_frames

Index = QModelIndex | QPersistentModelIndex
ROOT_INDEX = QModelIndex()


class Column(IntEnum):
    TRACK = 0
    TITLE = 1
    ARTIST = 2
    START = 3
    LENGTH = 4
    GAP = 5
    SIZE = 6
    COMPRESSED = 7
    COPY_CRC = 8
    TEST_CRC = 9
    COPY_STATUS = 10
    PEAK = 11
    COMPOSER = 12


HEADERS = (
    "Track",
    "Title",
    "Artist",
    "Start",
    "Length",
    "Gap",
    "Size",
    "Compr. Size",
    "Read CRC",
    "Test CRC",
    "Copy Status",
    "Peak",
    "Composer",
)
EDITABLE = {Column.TITLE: "title", Column.ARTIST: "artist", Column.COMPOSER: "composer"}


class TrackModel(QAbstractTableModel):
    checked_changed = Signal()

    def __init__(self) -> None:
        super().__init__()

        self.tracks: list[Track] = []
        self.number_offset = 0

    def replace(self, tracks: list[Track]) -> None:
        self.beginResetModel()
        self.tracks = tracks
        self.endResetModel()
        self.checked_changed.emit()

    def rowCount(self, parent: Index = ROOT_INDEX) -> int:
        return 0 if parent.isValid() else len(self.tracks)

    def columnCount(self, parent: Index = ROOT_INDEX) -> int:
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(
                Qt.AlignmentFlag.AlignVCenter
                | (
                    Qt.AlignmentFlag.AlignLeft
                    if section < 3
                    else Qt.AlignmentFlag.AlignHCenter
                )
            )

        if (
            role == Qt.ItemDataRole.DisplayRole
            and orientation == Qt.Orientation.Horizontal
        ):
            return HEADERS[section] if 0 <= section < len(HEADERS) else None

        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self.tracks):
            return None

        track = self.tracks[index.row()]
        column = Column(index.column())
        if role == Qt.ItemDataRole.CheckStateRole and column == Column.TRACK:
            return Qt.CheckState.Checked if track.checked else Qt.CheckState.Unchecked

        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(
                Qt.AlignmentFlag.AlignVCenter
                | (
                    Qt.AlignmentFlag.AlignLeft
                    if column in EDITABLE
                    else Qt.AlignmentFlag.AlignHCenter
                )
            )

        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return None

        match column:
            case Column.TRACK:
                return f"{track.number + self.number_offset:02}"
            case Column.TITLE:
                return track.title
            case Column.ARTIST:
                return track.artist
            case Column.COMPOSER:
                return track.composer
            case Column.START:
                return format_frames(track.display_start_frames)
            case Column.LENGTH:
                return format_frames(track.display_length_frames)
            case Column.GAP:
                return (
                    "Unknown"
                    if track.gap_frames is None
                    else format_frames(track.gap_frames)
                )
            case Column.SIZE:
                return f"{track.display_length_frames * 2352 / 1048576:.2f} MB"
            case Column.COPY_CRC:
                return track.copy_crc
            case Column.TEST_CRC:
                return track.test_crc
            case Column.COPY_STATUS:
                return track.copy_status
            case Column.PEAK:
                return track.peak
            case _:
                return ""

    def flags(self, index: Index) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags

        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

        if index.column() in EDITABLE:
            flags |= Qt.ItemFlag.ItemIsEditable

        if index.column() == Column.TRACK:
            flags |= Qt.ItemFlag.ItemIsUserCheckable

        return flags

    def setData(
        self, index: Index, value: object, role: int = Qt.ItemDataRole.EditRole
    ) -> bool:
        if not index.isValid() or not 0 <= index.row() < len(self.tracks):
            return False

        track = self.tracks[index.row()]

        if role == Qt.ItemDataRole.CheckStateRole and index.column() == Column.TRACK:
            track.checked = value in (
                Qt.CheckState.Checked,
                Qt.CheckState.Checked.value,
            )
            self.dataChanged.emit(index, index, [role])
            self.checked_changed.emit()

            return True

        if (
            role == Qt.ItemDataRole.EditRole
            and index.column() in EDITABLE
            and isinstance(value, str)
        ):
            setattr(track, EDITABLE[Column(index.column())], value[:127])
            self.dataChanged.emit(index, index, [role, Qt.ItemDataRole.DisplayRole])
            return True

        return False

    def check_rows(self, rows: list[int], checked: bool) -> None:
        for row in rows:
            if 0 <= row < len(self.tracks):
                self.tracks[row].checked = checked

        self.refresh()
        self.checked_changed.emit()

    def check_all(self, checked: bool) -> None:
        self.check_rows(list(range(len(self.tracks))), checked)

    def invert_checks(self) -> None:
        for track in self.tracks:
            track.checked = not track.checked

        self.refresh()
        self.checked_changed.emit()

    def refresh(self) -> None:
        if self.tracks:
            self.dataChanged.emit(
                self.index(0, 0), self.index(len(self.tracks) - 1, len(HEADERS) - 1)
            )

    def sort(
        self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder
    ) -> None:
        keys = {
            Column.TRACK: "number",
            Column.TITLE: "title",
            Column.ARTIST: "artist",
            Column.START: "display_start_frames",
            Column.LENGTH: "display_length_frames",
            Column.COMPOSER: "composer",
        }

        field = keys.get(Column(column)) if 0 <= column < len(HEADERS) else None
        if field is None:
            return

        self.layoutAboutToBeChanged.emit()
        old_indices = self.persistentIndexList()
        old_rows = [self.tracks[index.row()] for index in old_indices]
        self.tracks.sort(
            key=lambda track: getattr(track, field),
            reverse=order == Qt.SortOrder.DescendingOrder,
        )
        positions = {id(track): row for row, track in enumerate(self.tracks)}
        self.changePersistentIndexList(
            old_indices,
            [
                self.index(positions[id(track)], index.column())
                for track, index in zip(old_rows, old_indices, strict=True)
            ],
        )
        self.layoutChanged.emit()
