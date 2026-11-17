"""Audition saved extraction audio without reopening the drive."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.audiofiles.source import DeferredFileSource
from openaudiocopy.core.editor.effects import GlitchRepair
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.playback.audition import Audition
from openaudiocopy.playback.service import PlaybackService


class AuditionDialog(QDialog):
    def __init__(
        self,
        auditions: tuple[Audition, ...],
        playback: PlaybackService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Possible Errors")
        self.resize(520, 430)
        self.playback = playback
        self._closing_result: int | None = None
        self.choices: dict[int, tuple[Audition, SampleRange]] = {}
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel("Select a track or read position to listen to saved audio.")
        )
        self.positions = QTreeWidget()
        self.positions.setHeaderHidden(True)
        for audition in auditions:
            label = f"Track {audition.track:02d} · {audition.path.name}"
            if audition.reason:
                label += f"\n{audition.reason}"
            item = QTreeWidgetItem([label])
            self._choice(item, audition, audition.whole)
            for region in audition.suspicious:
                start, end = region.start // 44100, region.end // 44100
                child = QTreeWidgetItem(
                    [
                        f"{start // 60:02d}:{start % 60:02d} – "
                        f"{end // 60:02d}:{end % 60:02d}"
                    ]
                )
                self._choice(child, audition, region)
                item.addChild(child)
            self.positions.addTopLevelItem(item)
        self.positions.expandAll()
        first = self.positions.topLevelItem(0)
        if first is not None:
            self.positions.setCurrentItem(first)
        layout.addWidget(self.positions)
        self.position = QLabel("Actual position: —")
        layout.addWidget(self.position)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        row = QHBoxLayout()
        self.play_button = QPushButton("Play")
        self.stop_button = QPushButton("Stop")
        self.inspect_button = QPushButton("Inspect audio")
        self.glitch_button = QPushButton("Glitch Removal")
        close = QPushButton("OK")
        for button in (
            self.play_button,
            self.stop_button,
            self.glitch_button,
            self.inspect_button,
            close,
        ):
            row.addWidget(button)
        layout.addLayout(row)
        self.play_button.clicked.connect(self.play)
        self.stop_button.clicked.connect(playback.stop)
        self.inspect_button.clicked.connect(self.inspect_audio)
        self.glitch_button.clicked.connect(self.remove_glitches)
        close.clicked.connect(self.accept)
        playback.changed.connect(self.refresh)
        playback.position_changed.connect(self.refresh_position)
        playback.idle.connect(self._released)
        playback.error.connect(self.message.setText)
        self.refresh()

    def _choice(
        self, item: QTreeWidgetItem, audition: Audition, region: SampleRange
    ) -> None:
        key = len(self.choices)
        item.setData(0, Qt.ItemDataRole.UserRole, key)
        self.choices[key] = (audition, region)

    def play(self) -> None:
        item = self.positions.currentItem()
        if item is None:
            return
        audition, region = self.choices[item.data(0, Qt.ItemDataRole.UserRole)]
        try:
            source = DeferredFileSource(audition.path)
            self.playback.play(source, Playlist((region,), (audition.path.name,)))
            self.message.clear()
        except Exception as error:
            self.message.setText(str(error))

    def refresh(self) -> None:
        self.play_button.setEnabled(not self.playback.busy)
        self.stop_button.setEnabled(self.playback.busy)
        self.inspect_button.setEnabled(not self.playback.busy)
        self.glitch_button.setEnabled(not self.playback.busy)
        self.refresh_position()

    def refresh_position(self) -> None:
        if self.playback.busy and self.playback.playlist is not None:
            _, address = self.playback.playlist.locate(self.playback.position)
            seconds = address // 44100
            self.position.setText(
                f"Actual position: {seconds // 60:02d}:{seconds % 60:02d}"
            )
        else:
            self.position.setText("Actual position: —")

    def inspect_audio(self) -> None:
        from openaudiocopy.ui.editor.inspection import show_child
        from openaudiocopy.ui.editor.window import EditorWindow

        item = self.positions.currentItem()
        if item is None or self.playback.busy:
            return
        audition, region = self.choices[item.data(0, Qt.ItemDataRole.UserRole)]
        dialog = EditorWindow(
            audition.path, self.playback, self, read_only=True, selection=region
        )
        show_child(dialog, self)

    def remove_glitches(self) -> None:
        from openaudiocopy.ui.editor.inspection import show_child
        from openaudiocopy.ui.editor.window import EditorWindow

        item = self.positions.currentItem()
        if item is None or self.playback.busy:
            return
        audition, region = self.choices[item.data(0, Qt.ItemDataRole.UserRole)]
        dialog = EditorWindow(
            audition.path,
            self.playback,
            self,
            selection=region,
            source_copy=True,
            initial_effect=GlitchRepair(1024),
            initial_effect_name="Glitch Removal",
        )
        show_child(dialog, self)

    def _released(self) -> None:
        if self._closing_result is not None:
            self.done(self._closing_result)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.playback.busy:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def done(self, result: int) -> None:
        if self.playback.busy:
            self._closing_result = result
            self.setEnabled(False)
            self.playback.stop()
            return
        self.playback.idle.disconnect(self._released)
        self.playback.changed.disconnect(self.refresh)
        self.playback.position_changed.disconnect(self.refresh_position)
        self.playback.error.disconnect(self.message.setText)
        self.playback.stop()
        super().done(result)
