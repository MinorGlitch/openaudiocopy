"""Track lyrics: EAC's Edit track lyrics dialog behind the Lyrics column, and
Database → Get Lyrics From Metadata Provider, which searches LRCLIB."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.models.tags import edit_tag_fields
from openaudiocopy.external.lrclib.search import LrclibSearch, LyricsCandidate
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.state import Track
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

# EAC's lyrics box holds 30,000 characters.
MAX_LYRICS = 30000


class LyricsDialog(QDialog):
    def __init__(self, lyrics: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.setWindowTitle("Edit track lyrics")
        self.resize(420, 480)

        self.text = QPlainTextEdit(lyrics[:MAX_LYRICS])
        self.text.setAccessibleName("Track lyrics")
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        layout = QVBoxLayout(self)
        layout.addWidget(self.text)
        layout.addWidget(self.buttons)

        self.text.textChanged.connect(self._limit)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        self.text.setFocus()

    def _limit(self) -> None:
        text = self.text.toPlainText()
        if len(text) <= MAX_LYRICS:
            return
        cursor = self.text.textCursor()
        position = min(cursor.position(), MAX_LYRICS)
        self.text.setPlainText(text[:MAX_LYRICS])
        cursor.setPosition(position)
        self.text.setTextCursor(cursor)

    def lyrics(self) -> str:
        return self.text.toPlainText()


def stored_lyrics(text: str) -> str:
    """Lyrics as the track keeps them: one newline style, within EAC's limit."""
    return "\n".join(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))[
        :MAX_LYRICS
    ].strip()


def _length(seconds: float | None) -> str:
    if seconds is None:
        return ""
    whole = round(seconds)
    return f"{whole // 60}:{whole % 60:02d}"


class LyricsSearchDialog(TaskDialog):
    """EAC's lyrics chooser, shown for one track after another.

    Accept takes the highlighted lyrics for the track, Never mind leaves the
    track as it is, and New Search searches again with the edited artist and
    title. Closing the window stops at the current track.
    """

    def __init__(
        self,
        tracks: list[Track],
        search: LrclibSearch,
        mode: FetchMode,
        parent: QWidget | None = None,
        *,
        album_artist: str = "",
    ) -> None:
        super().__init__(parent)
        self.tracks = tracks
        self.album_artist = album_artist
        self.search = search
        self.mode = mode
        self.index = 0
        self.candidates: tuple[LyricsCandidate, ...] = ()
        # Tracks whose lyrics this window changed, for the caller to refresh.
        self.changed: list[Track] = []

        self.resize(720, 520)

        self.artist = QLineEdit()
        self.artist.setAccessibleName("Artist")
        self.title_field = QLineEdit()
        self.title_field.setAccessibleName("Title")
        self.new_search = QPushButton("New Search")

        self.results = QTreeWidget()
        self.results.setAccessibleName("Lyrics found")
        self.results.setRootIsDecorated(False)
        self.results.setHeaderLabels(["Artist", "Title", "Album", "Length"])
        self.results.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("Lyrics")
        self.status = QLabel()
        self.status.setWordWrap(True)

        self.accept_button = QPushButton("Accept")
        self.accept_button.setDefault(True)
        self.skip_button = QPushButton("Never mind")

        search_row = QFormLayout()
        search_row.addRow("Artist:", self.artist)
        title_row = QHBoxLayout()
        title_row.addWidget(self.title_field, 1)
        title_row.addWidget(self.new_search)
        search_row.addRow("Title:", title_row)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.results)
        splitter.addWidget(self.preview)
        buttons = QHBoxLayout()
        buttons.addWidget(self.status, 1)
        buttons.addWidget(self.accept_button)
        buttons.addWidget(self.skip_button)
        layout = QVBoxLayout(self)
        layout.addLayout(search_row)
        layout.addWidget(splitter, 1)
        layout.addLayout(buttons)

        self.new_search.clicked.connect(self._search)
        self.title_field.returnPressed.connect(self._search)
        self.artist.returnPressed.connect(self._search)
        self.results.currentItemChanged.connect(self._show_selected)
        self.results.itemDoubleClicked.connect(lambda *_args: self._accept_track())
        self.accept_button.clicked.connect(self._accept_track)
        self.skip_button.clicked.connect(self._next_track)

        self._show_track()

    @property
    def track(self) -> Track:
        return self.tracks[self.index]

    def _show_track(self) -> None:
        track = self.track
        self.setWindowTitle(f"Get Lyrics · Track {track.number:02d}")
        self.artist.setText(track.artist or self.album_artist)
        self.title_field.setText(track.title)
        self._search()

    def _search(self) -> None:
        if self.busy:
            return
        artist, title = self.artist.text(), self.title_field.text()
        self.candidates = ()
        self.results.clear()
        self.preview.clear()
        self.status.setText("Searching LRCLIB…")
        self._set_controls(False)
        self.runner.start(
            lambda cancel: self.search.search(artist, title, cancel, mode=self.mode)
        )

    def _set_controls(self, enabled: bool) -> None:
        for widget in (self.new_search, self.artist, self.title_field):
            widget.setEnabled(enabled)
        self.accept_button.setEnabled(enabled and bool(self.candidates))

    def task_finished(self, result: TaskResult) -> None:
        if result.cancelled:
            return
        value = result.value
        if isinstance(value, tuple):
            self.candidates = tuple(
                item for item in value if isinstance(item, LyricsCandidate)
            )
        for candidate in self.candidates:
            note = " (instrumental)" if candidate.instrumental else ""
            QTreeWidgetItem(
                self.results,
                [
                    candidate.artist,
                    candidate.title + note,
                    candidate.album,
                    _length(candidate.duration),
                ],
            )
        if result.error:
            self.status.setText(result.error)
        elif not self.candidates:
            self.status.setText("No lyrics were found. Edit the search and try again.")
        else:
            self.status.setText("")
            first = self.results.topLevelItem(0)
            if first is not None:
                self.results.setCurrentItem(first)
        self._set_controls(True)
        self.title_field.setFocus()

    def _selected(self) -> int:
        return self.results.currentIndex().row()

    def _show_selected(self) -> None:
        row = self._selected()
        if 0 <= row < len(self.candidates):
            self.preview.setPlainText(self.candidates[row].lyrics)

    def _accept_track(self) -> None:
        row = self._selected()
        if self.busy or not 0 <= row < len(self.candidates):
            return
        # As in EAC, accepting empty lyrics leaves the track's own.
        lyrics = stored_lyrics(self.candidates[row].lyrics)
        if lyrics:
            self.track.tags = edit_tag_fields(self.track.tags, {"LYRICS": lyrics})
            self.changed.append(self.track)
        self._next_track()

    def _next_track(self) -> None:
        if self.busy:
            return
        self.index += 1
        if self.index >= len(self.tracks):
            self.accept()
            return
        self._show_track()
