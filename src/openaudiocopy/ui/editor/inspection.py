"""Linked, read-only comparison of two saved audio files."""

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.files import open_document
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult
from openaudiocopy.ui.widgets.window_animation import WindowAnimation

from .canvas_marks import CanvasMark
from .view import AudioView


def show_child(dialog: QDialog, parent: QWidget) -> None:
    ancestor: QWidget | None = parent
    while ancestor is not None:
        show = getattr(ancestor, "show_dialog", None)
        if show is not None:
            show(dialog)
            return
        ancestor = ancestor.parentWidget()
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    dialog.show()


class ComparisonInspector(TaskDialog):
    def __init__(
        self,
        first: Path,
        second: Path,
        playback: PlaybackService,
        parent: QWidget | None = None,
        *,
        offset: int | None = None,
        selection: SampleRange | None = None,
    ) -> None:
        super().__init__(parent)
        self.paths = (first, second)
        self.playback = playback
        self.offset = offset or 0
        self.initial_selection = selection
        self.documents: tuple[AudioDocument, AudioDocument] | None = None
        self._linking = False
        self._dismissed = False
        self._playhead_animation = WindowAnimation(self, self.paint_playhead)
        self.setWindowTitle("Compare Waveforms and Spectrograms")
        self.resize(1320, 760)
        self.views = (AudioView(), AudioView())
        self.status = QLabel("Opening audio…")
        self.status.setWordWrap(True)
        self.buttons = (QPushButton("Listen to first"), QPushButton("Listen to second"))
        stop = QPushButton("Stop")
        close = QPushButton("Close")
        title = "Original file positions; offset not determined"
        if offset is not None:
            title = f"Linked positions · second file offset {offset:+,} samples"
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(title))
        columns = QHBoxLayout()
        for index, view in enumerate(self.views):
            column = QVBoxLayout()
            column.addWidget(QLabel(self.paths[index].name))
            column.addWidget(view, 1)
            column.addWidget(self.buttons[index])
            columns.addLayout(column, 1)
            view.selected.connect(
                lambda start, end, index=index: self.select(index, start, end)
            )
            view.range_changed.connect(
                lambda start, end, index=index: self.link_range(index, start, end)
            )
            view.settled.connect(self._settled)
            self.buttons[index].clicked.connect(
                lambda _checked=False, index=index: self.play(index)
            )
            self.buttons[index].setEnabled(False)
        layout.addLayout(columns, 1)
        layout.addWidget(self.status)
        controls = QHBoxLayout()
        controls.addWidget(stop)
        controls.addStretch()
        controls.addWidget(close)
        layout.addLayout(controls)
        stop.clicked.connect(playback.stop)
        close.clicked.connect(self.reject)
        playback.idle.connect(self._settled)
        playback.changed.connect(self.playback_changed)
        playback.position_changed.connect(self.playback_position_changed)
        playback.error.connect(self.status.setText)
        QTimer.singleShot(0, self.load)

    @property
    def busy(self) -> bool:
        return self.runner.busy or any(view.busy for view in self.views)

    def load(self) -> None:
        if self._closing:
            return

        def opened(cancel: CancellationToken) -> tuple[AudioDocument, AudioDocument]:
            return open_document(self.paths[0], cancel), open_document(
                self.paths[1], cancel
            )

        self.runner.start(opened)

    def _task_finished(self, result: TaskResult) -> None:
        self.task_finished(result)

    def task_finished(self, result: TaskResult) -> None:
        if (
            isinstance(result.value, tuple)
            and len(result.value) == 2
            and all(isinstance(d, AudioDocument) for d in result.value)
        ):
            first, second = result.value
            assert isinstance(first, AudioDocument) and isinstance(
                second, AudioDocument
            )
            self.documents = first, second
            self._linking = True
            for view, document in zip(self.views, self.documents, strict=True):
                view.set_audio(document.snapshot, reset=True)
            self._linking = False
            if self.initial_selection is not None:
                selected = self.initial_selection
                self.select(0, selected.start, selected.end)
                for view in self.views:
                    first, end = view.canvas.selection
                    if end > first:
                        view.canvas.set_marks(
                            (CanvasMark(first, end, "Comparison region", "comparison"),)
                        )
                self.views[0].set_range(selected.start - 4410, selected.end + 4410)
            self.status.setText(
                "Select or zoom either file. Both plots use the same "
                "0 to −120 dBFS scale. Time axes show each file's own positions."
            )
            for button in self.buttons:
                button.setEnabled(not self._closing)
        else:
            self.status.setText(result.error or "Opening cancelled.")
        self._settled()

    def select(self, index: int, start: int, end: int) -> None:
        if self.documents is None:
            return
        shift = self.offset if index == 0 else -self.offset
        self.views[index].select(start, end)
        other = self.documents[1 - index].snapshot
        self.views[1 - index].select(
            max(0, min(other.frames, start + shift)),
            max(0, min(other.frames, end + shift)),
        )

    def link_range(self, index: int, start: int, end: int) -> None:
        if self._linking or self.documents is None:
            return
        self._linking = True
        shift = self.offset if index == 0 else -self.offset
        self.views[1 - index].set_range(start + shift, end + shift)
        self._linking = False

    def play(self, index: int) -> None:
        if self.documents is None or self._closing:
            return
        source = self.documents[index].snapshot
        start, end = self.views[index].canvas.selection
        if start == end:
            start, end = self.views[index].canvas.first, self.views[index].canvas.end
        region = SampleRange(SampleFramePosition(start), SampleFramePosition(end))
        if region.frames:
            self.playback.play(source, Playlist((region,), (self.paths[index].name,)))

    def playback_changed(self) -> None:
        owned = self.documents is not None and any(
            self.playback.source is document.snapshot for document in self.documents
        )
        if owned and self.playback.state in (
            PlaybackState.PLAYING,
            PlaybackState.BUFFERING,
        ):
            self._playhead_animation.start()
        else:
            self._playhead_animation.stop()
        self.update_playhead()

    def playback_position_changed(self) -> None:
        if not self._playhead_animation.running:
            self.update_playhead()

    def paint_playhead(self) -> None:
        self.update_playhead(immediate=True)

    def update_playhead(self, *, immediate: bool = False) -> None:
        if self.documents is None:
            return
        if self.playback.state in (PlaybackState.STOPPED, PlaybackState.FAILED):
            for view in self.views:
                view.canvas.set_playhead(None, immediate=immediate)
            return
        for index, document in enumerate(self.documents):
            if self.playback.source is not document.snapshot:
                continue
            playlist = self.playback.playlist
            if playlist is None:
                return
            frame = playlist.ranges[0].start + self.playback.current_position()
            self.views[index].canvas.set_playhead(frame, immediate=immediate)
            shift = self.offset if index == 0 else -self.offset
            self.views[1 - index].canvas.set_playhead(
                frame + shift, immediate=immediate
            )
            return

    def reject(self) -> None:
        self._closing = True
        self.runner.cancel()
        self.playback.stop()
        for view in self.views:
            view.shutdown()
        self._settled()

    def _settled(self) -> None:
        if self._closing and not self.runner.busy:
            for view in self.views:
                view.shutdown()
            if not self.busy and not self.playback.busy:
                self.done(QDialog.DialogCode.Rejected)

    def done(self, result: int) -> None:
        if not self._closing:
            self.reject()
            return
        if self.busy or self.playback.busy or self._dismissed:
            return
        self._dismissed = True
        self._playhead_animation.stop()
        self.playback.changed.disconnect(self.playback_changed)
        self.playback.position_changed.disconnect(self.playback_position_changed)
        self.playback.idle.disconnect(self._settled)
        self.playback.error.disconnect(self.status.setText)
        self.documents = None
        super().done(result)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.reject()
        if self._dismissed:
            event.accept()
        else:
            event.ignore()
