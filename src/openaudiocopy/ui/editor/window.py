"""Audio editor orchestration; processing and file ownership stay in services."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QImage, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.editor.clipboard import MatchedEdit
from openaudiocopy.application.editor.document import AudioDocument, Edit
from openaudiocopy.application.editor.files import (
    SavedAudio,
)
from openaudiocopy.application.editor.opening import ConversionOffer, prepare_open
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.editor.effects import (
    Effect,
    NoiseProfile,
    Pop,
)
from openaudiocopy.core.editor.peaks import PeakResult
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.formats import audio_filter
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult
from openaudiocopy.ui.widgets.window_animation import WindowAnimation

from .canvas_marks import CanvasMark
from .clipboard_tools import ClipboardTools
from .commands import EditorCommands
from .menus import editor_menus
from .noise_tools import NoiseTools
from .progress import WorkerProgress
from .results import PopListModel
from .status import EditorStatusBar
from .transport import EditorTransport
from .view import AudioView


class EditorWindow(TaskDialog):
    def __init__(
        self,
        path: Path | None,
        playback: PlaybackService | None = None,
        parent: QWidget | None = None,
        *,
        read_only: bool = False,
        selection: SampleRange | None = None,
        working_directory: Path | None = None,
        follow_playback: bool = True,
        source_copy: bool = False,
        initial_effect: Effect | None = None,
        initial_effect_name: str = "Process audio",
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Window)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.document: AudioDocument | None = None
        self.preview: Edit | None = None
        self.preview_effect_settings: Effect | None = None
        self.noise_profile: NoiseProfile | None = None
        self._owns_playback_service = playback is None
        self._shutting_output = False
        self.playback = playback if playback is not None else PlaybackService(self)
        self.read_only = read_only
        if read_only and (source_copy or initial_effect is not None):
            raise ValueError("An audio inspection cannot apply edits")
        self.source_copy = source_copy
        self.initial_effect = initial_effect
        self.initial_effect_name = initial_effect_name
        self.initial_selection = selection
        self.working_directory = working_directory
        self.follow_playback = follow_playback
        self._operation = ""
        self._operation_region: SampleRange | None = None
        self._operation_channels = 3
        self._preview_mark: CanvasMark | None = None
        self._noise_mark: CanvasMark | None = None
        self._inspection_mark: CanvasMark | None = None
        self._save_audio: AudioSnapshot | None = None
        self._save_selection = False
        self._close_after_save = False
        self._dismissed = False
        self._playing: AudioSnapshot | None = None
        self.edit_actions: list[QAction] = []
        self.commands = EditorCommands(self)
        self.clipboard_tools = ClipboardTools(self)
        self.noise_tools = NoiseTools(self)
        self.clipboard_actions: list[QAction] = []
        self.noise_preview_actions: list[QAction] = []
        self.noise_save_action = QAction(self)
        self.worker_progress = WorkerProgress(self, self.update_progress)
        self._playhead_animation = WindowAnimation(self, self.paint_playhead)
        self.undo_action = QAction(self)
        self.redo_action = QAction(self)
        self.paste_action = QAction(self)
        self.setWindowTitle("Inspect Audio" if read_only else "Process Audio")
        self.resize(1120, 800)

        self.view = AudioView()
        self.start = QSpinBox()
        self.end = QSpinBox()
        for field in (self.start, self.end):
            field.setRange(0, 2_147_483_647)
            field.setGroupSeparatorShown(True)
            field.setMinimumWidth(135)
            field.setMinimumHeight(36)
        self.start.setAccessibleName("Selection start in stereo samples")
        self.end.setAccessibleName("Selection end in stereo samples")
        self.channels = QComboBox()
        self.channels.addItems(("Both channels", "Left channel", "Right channel"))
        self.channels.setMinimumHeight(36)
        self.duration = QLabel("Length: 0.000000 s")
        self.original_button = QPushButton("Original")
        self.apply_button = QPushButton("Apply")
        self.discard_button = QPushButton("Discard")
        self.pop_choices = QComboBox()
        self.pop_model = PopListModel(self)
        self.pop_choices.setModel(self.pop_model)
        self.pop_choices.setPlaceholderText("Choose a suspected pop")
        self.pop_choices.setFixedWidth(160)
        self.pop_choices.hide()
        self.status_bar = EditorStatusBar()
        self.status = self.status_bar.message
        self.progress = self.status_bar.progress
        self.cancel_button = self.status_bar.cancel
        self.original_button.setToolTip("Play the original audio")
        self.apply_button.setToolTip("Apply the previewed edit")
        self.discard_button.setToolTip("Discard the previewed edit")
        for button in (self.original_button, self.apply_button, self.discard_button):
            button.setAutoDefault(False)
            button.setFixedHeight(32)

        self.context_controls = QWidget()
        buttons = QHBoxLayout(self.context_controls)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(4)
        for widget in (
            self.pop_choices,
            self.original_button,
            self.apply_button,
            self.discard_button,
        ):
            buttons.addWidget(widget)
        selection_details = QWidget()
        selection_details.setFixedHeight(40)
        details = QHBoxLayout(selection_details)
        details.setContentsMargins(0, 0, 0, 0)
        details.addWidget(self.duration)
        details.addWidget(self.status_bar, 1)
        details.addWidget(self.context_controls)

        selection_controls = QWidget()
        selection_row = QGridLayout(selection_controls)
        selection_row.setContentsMargins(0, 0, 0, 0)
        selection_row.setHorizontalSpacing(12)
        selection_row.setVerticalSpacing(12)
        for column, (label, field) in enumerate(
            (
                ("Start · samples", self.start),
                ("End · samples", self.end),
                ("Edit channels", self.channels),
            )
        ):
            caption = QLabel(label)
            caption.setFixedHeight(20)
            selection_row.addWidget(caption, 0, column)
            selection_row.addWidget(field, 1, column)
            selection_row.setColumnStretch(column, 1)
        selection_row.setRowMinimumHeight(1, 36)
        selection_row.addWidget(selection_details, 2, 0, 1, 3)

        self.transport = EditorTransport(self.playback, selection_controls)
        self.transport.follow_button.setChecked(follow_playback)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 6)
        layout.setSpacing(6)
        layout.setMenuBar(editor_menus(self))
        layout.addWidget(self.view, 1)
        layout.addWidget(self.transport)

        self.start.valueChanged.connect(self.selection_edited)
        self.end.valueChanged.connect(self.selection_edited)
        self.view.selected.connect(self.select)
        self.view.navigated.connect(
            lambda: self.transport.follow_button.setChecked(False)
        )
        self.transport.follow_changed.connect(self.set_follow_playback)
        self.view.settled.connect(self._settled)
        self.transport.toggle_requested.connect(self.toggle_playback)
        self.transport.start_requested.connect(self.go_to_start)
        self.transport.end_requested.connect(self.go_to_end)
        self.original_button.clicked.connect(lambda: self.play(original=True))
        self.transport.stop_requested.connect(self.stop)
        self.apply_button.clicked.connect(self.commands.apply_preview)
        self.discard_button.clicked.connect(self.commands.discard_preview)
        self.pop_choices.activated.connect(self.commands.select_pop)
        self.cancel_button.clicked.connect(self.runner.cancel)
        self.playback.changed.connect(self.playback_changed)
        self.playback.position_changed.connect(self.playback_position_changed)
        self.playback.idle.connect(self._settled)
        self.playback.error.connect(self.playback_error)
        self.refresh()
        if path is not None:
            QTimer.singleShot(0, lambda: self.load(path))

    @property
    def busy(self) -> bool:
        return self.runner.busy or self.view.busy

    def working(self) -> bool:
        return self.runner.busy or self._closing or self._dismissed

    def editable(self) -> bool:
        return (
            self.document is not None
            and not self.working()
            and not self.read_only
            and self.preview is None
        )

    def selected_region(self, *, whole_if_empty: bool = True) -> SampleRange:
        assert self.document is not None
        start, end = sorted((self.start.value(), self.end.value()))
        if start == end and whole_if_empty:
            start, end = 0, self.document.snapshot.frames
        return SampleRange(SampleFramePosition(start), SampleFramePosition(end))

    def select(self, start: int, end: int) -> None:
        if self.document is None:
            return
        length = self.document.snapshot.frames
        start, end = max(0, min(start, length)), max(0, min(end, length))
        for field, value in ((self.start, start), (self.end, end)):
            field.blockSignals(True)
            field.setValue(value)
            field.blockSignals(False)
        self.selection_changed()

    def selection_edited(self) -> None:
        self.transport.follow_button.setChecked(False)
        self.selection_changed()

    def selection_changed(self) -> None:
        if self.document is None:
            return
        region = self.selected_region(whole_if_empty=False)
        self.view.select(region.start, region.end)
        self.duration.setText(f"Length: {region.frames / 44100:.6f} s")
        if self._playing is None:
            self.transport.set_position(region.start)

    def select_all(self) -> None:
        if self.document:
            self.select(0, self.document.snapshot.frames)

    def refresh(self) -> None:
        editable = self.editable()
        for action in self.edit_actions:
            action.setEnabled(editable)
        doc = self.document
        self.undo_action.setEnabled(editable and bool(doc and doc.undo_label))
        self.redo_action.setEnabled(editable and bool(doc and doc.redo_label))
        self.undo_action.setText("Undo " + (doc.undo_label if doc else ""))
        self.redo_action.setText("Redo " + (doc.redo_label if doc else ""))
        self.paste_action.setEnabled(editable and self.commands.can_paste)
        for action in self.clipboard_actions:
            action.setEnabled(editable and self.commands.can_paste)
        for action in self.noise_preview_actions:
            action.setEnabled(self.noise_tools.can_listen)
        self.noise_save_action.setEnabled(
            self.noise_profile is not None and not self.working()
        )
        ready = bool(doc and doc.snapshot.frames and not self.working())
        self.transport.set_state(
            ready=ready,
            owned=self._playing is not None and self.playback.source is self._playing,
        )
        for button in (self.original_button, self.apply_button, self.discard_button):
            button.setVisible(self.preview is not None)
            button.setEnabled(not self.working())
        self.context_controls.setVisible(
            not self.working()
            and (self.preview is not None or bool(self.pop_model.results))
        )
        self.channels.setEnabled(editable)
        self.cancel_button.setVisible(self.runner.busy)
        self.progress.setVisible(self.runner.busy)
        if doc:
            name = doc.path.name if doc.path else "Untitled"
            if doc.path is None and doc.protected_source is not None:
                suffix = "copy" if self.source_copy else "CD quality"
                name = doc.protected_source.stem + " — " + suffix
            prefix = "Inspect Audio" if self.read_only else "Process Audio"
            self.setWindowTitle(f"{prefix} — {name}" + (" *" if doc.modified else ""))

    def changed_audio(self) -> None:
        assert self.document is not None
        self.preview_effect_settings = None
        self.noise_tools.reset()
        self._preview_mark = self._noise_mark = self._inspection_mark = None
        self.view.canvas.set_marks(())
        self.stop()
        self.pop_model.set_results(())
        self.pop_choices.hide()
        self.view.set_audio(self.document.snapshot)
        for field in (self.start, self.end):
            field.setMaximum(self.document.snapshot.frames)
        self.selection_changed()
        self.refresh()

    def play(self, *, original: bool = False) -> None:
        if self.document is None or self.working():
            return
        source = (
            self.preview.after
            if self.preview and not original
            else self.document.snapshot
        )
        if not source.frames:
            return
        region = self.selected_region(whole_if_empty=False)
        if not region.frames:
            region = SampleRange(region.start, SampleFramePosition(source.frames))
        if not region.frames:
            return
        from openaudiocopy.core.loudness.tags import remove_gain

        tags = self.document.metadata.tags
        if self.document.modified or (self.preview and not original):
            tags = remove_gain(tags)
        self.play_audio(source, region, tags, "Selected audio")

    def play_audio(
        self, source: AudioSnapshot, region: SampleRange, tags: AudioTags, label: str
    ) -> None:
        self._playing = source
        self.playback.play(source, Playlist((region,), (label,)), tags=tags)
        self.refresh()

    def toggle_playback(self) -> None:
        if (
            self._closing
            or self._dismissed
            or self.playback.state == PlaybackState.STOPPING
        ):
            return
        if self._playing is not None and self.playback.source is self._playing:
            self.playback.pause()
        else:
            self.play()

    def go_to_start(self) -> None:
        if self._playing is not None and self.playback.source is self._playing:
            self.playback.seek(0)
        elif self.document is not None:
            self.select(0, 0)
            self.view.set_range(0, self.view.canvas.end - self.view.canvas.first)

    def go_to_end(self) -> None:
        self.stop()
        if self.document is not None:
            end = self.document.snapshot.frames
            length = self.view.canvas.end - self.view.canvas.first
            self.select(end, end)
            self.view.set_range(end - length, end)
            self.transport.set_position(end)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and not self.read_only:
            # Process Audio is a document window, not an Escape-dismissed dialog.
            event.ignore()
            return
        if event.key() == Qt.Key.Key_Space and not event.modifiers():
            if not event.isAutoRepeat():
                self.toggle_playback()
            event.accept()
            return
        super().keyPressEvent(event)

    def stop(self) -> None:
        if self._playing is not None:
            self.playback.stop()

    def set_follow_playback(self, enabled: bool) -> None:
        self.follow_playback = enabled
        if enabled:
            self.update_playhead()

    def playback_changed(self) -> None:
        active = (
            self._playing is not None
            and self.playback.source is self._playing
            and self.playback.state in (PlaybackState.PLAYING, PlaybackState.BUFFERING)
        )
        if active:
            self._playhead_animation.start()
        else:
            self._playhead_animation.stop()
        self.update_playhead()
        self.refresh()

    def playback_position_changed(self) -> None:
        # Paused seeks need an immediate update. During playback the display
        # refresh samples the current audio position immediately before painting.
        if not self._playhead_animation.running:
            self.update_playhead()

    def paint_playhead(self) -> None:
        self.update_playhead(immediate=True)

    def update_playhead(self, *, immediate: bool = False) -> None:
        if self._playing is None or self.playback.source is not self._playing:
            self.view.canvas.set_playhead(None, immediate=immediate)
            return
        playlist = self.playback.playlist
        if playlist:
            frame = playlist.ranges[0].start + self.playback.current_position()
            if (
                self.follow_playback
                and self.playback.state == PlaybackState.PLAYING
                and not self.view.canvas.first <= frame < self.view.canvas.end
            ):
                length = self.view.canvas.end - self.view.canvas.first
                # Keep page boundaries fixed even when a display refresh arrives
                # after the audio has crossed one or several visible intervals.
                page = (frame - self.view.canvas.first) // length
                first = self.view.canvas.first + page * length
                self.view.set_range(first, first + length, user=False)
            self.view.canvas.set_playhead(frame, immediate=immediate)
            self.transport.set_position(frame)

    def playback_error(self, text: str) -> None:
        if self._playing is not None:
            self.status.setText(text)

    def start_operation(self, operation: Callable[[CancellationToken], object]) -> None:
        self.worker_progress.start()
        self.runner.start(operation)

    def update_progress(self, stage: str, done: int, total: int) -> None:
        if not self.runner.busy:
            return
        self.status.setText(stage)
        self.progress.setRange(0, 1000 if total else 0)
        if total:
            self.progress.setValue(done * 1000 // total)

    def load(self, path: Path) -> None:
        if self.working():
            return
        self.stop()
        self._operation = "open"
        self.start_operation(
            lambda cancel: prepare_open(
                path,
                cancel,
                self.worker_progress.report,
                working_directory=self.working_directory,
            )
        )
        self.status.setText("Opening audio…")
        self.progress.setRange(0, 0)
        self.refresh()

    def open_file(self) -> None:
        if self.working() or self.preview:
            return
        if self.document and self.document.modified:
            self.status.setText(
                "Save your changes or undo them before opening another file."
            )
            return
        name, _ = QFileDialog.getOpenFileName(self, "Open Audio", "", audio_filter())
        if name:
            self.clear_initial_request()
            self.load(Path(name))

    def clear_initial_request(self) -> None:
        self.initial_selection = None
        self.initial_effect = None

    def load_example(self) -> None:
        from openaudiocopy.demo.editor import example_document

        if self.working() or self.preview:
            return
        if self.document and self.document.modified:
            self.status.setText("Save your changes before opening the example audio.")
            return
        self.stop()
        self.clear_initial_request()
        self._operation = "open"
        self.start_operation(
            lambda cancel: example_document(cancel, self.working_directory)
        )
        self.status.setText("Opening example audio…")
        self.refresh()

    def save_file(self, *, save_as: bool = False, selection: bool = False) -> None:
        from .saving import save_editor

        save_editor(self, save_as=save_as, selection=selection)

    def export_spectrogram(self) -> None:
        if self.working() or self.view.busy:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Spectrogram", "spectrogram.png", "PNG images (*.png)"
        )
        if not path:
            return
        try:
            snapshot = self.view.canvas.export_snapshot()
        except ValueError as error:
            self.status.setText(str(error))
            return

        from .canvas_export import write_export

        destination = Path(path)

        def export(cancel: CancellationToken) -> Path:
            write_export(snapshot, destination, cancel)
            return destination

        self._operation = "spectrogram"
        self.start_operation(export)
        self.status.setText("Saving spectrogram…")
        self.progress.setRange(0, 0)
        self.refresh()

    def copy_view(self) -> None:
        if self.working() or self.view.busy:
            return
        try:
            snapshot = self.view.canvas.export_snapshot(mode=self.view.canvas.mode)
        except ValueError as error:
            self.status.setText(str(error))
            return

        from .canvas_export import render_image

        self._operation = "copy_view"
        self.start_operation(lambda cancel: render_image(snapshot, cancel))
        self.status.setText("Preparing image for the clipboard…")
        self.progress.setRange(0, 0)
        self.refresh()

    def _task_finished(self, result: TaskResult) -> None:
        self.task_finished(result)

    def task_finished(self, result: TaskResult) -> None:
        self.worker_progress.stop()
        if result.error or result.cancelled:
            if self._operation in ("open", "convert_open"):
                self.clear_initial_request()
            self.status.setText(
                result.error or "Operation cancelled. Audio is unchanged."
            )
            if self._close_after_save:
                self._close_after_save = False
                self._cancel_parent_close()
        elif isinstance(result.value, ConversionOffer):
            from .opening import offer_conversion

            offer_conversion(self, result.value)
        elif isinstance(result.value, AudioDocument):
            self.document = (
                result.value.copy_for_editing() if self.source_copy else result.value
            )
            self.preview = None
            self.preview_effect_settings = None
            self.noise_tools.reset()
            self.noise_profile = None
            self._preview_mark = self._noise_mark = self._inspection_mark = None
            self.view.canvas.set_marks(())
            self.pop_model.set_results(())
            for field in (self.start, self.end):
                field.setMaximum(self.document.snapshot.frames)
            self.view.set_audio(self.document.snapshot, reset=True)
            self.select(0, 0)
            if self.initial_selection:
                if self.initial_effect is None:
                    self._inspection_mark = CanvasMark(
                        self.initial_selection.start,
                        self.initial_selection.end,
                        "Inspection region",
                        "comparison",
                    )
                    self.update_marks()
                self.select(self.initial_selection.start, self.initial_selection.end)
                self.view.set_range(
                    self.initial_selection.start, self.initial_selection.end
                )
            self.status.setText(" · ".join(self.document.metadata.warnings) or "")
            self._preview_initial_effect()
            self.clear_initial_request()
        elif isinstance(result.value, MatchedEdit):
            if not self._closing:
                match = result.value.match
                self._operation_region = match.region
                self.select(match.region.start, match.region.end)
                self.show_preview(result.value.edit)
                description = (
                    "Exact prefix match" if match.score == 0 else "Closest match"
                )
                if match.ambiguous:
                    description += (
                        f" · {match.tied_positions} equal matches; previewing first"
                    )
                self.status.setText(description + " · Review before applying")
        elif isinstance(result.value, Edit):
            if not self._closing:
                self.show_preview(result.value)
        elif self._operation in ("peak", "play_peak"):
            if isinstance(result.value, PeakResult) and not self._closing:
                peak = result.value
                region = (
                    peak.audition_range
                    if self._operation == "play_peak"
                    else peak.selection_range
                )
                self.select(region.start, region.end)
                self._inspection_mark = CanvasMark(
                    peak.frame, peak.frame + 1, "Peak", "comparison", 1 << peak.channel
                )
                self.update_marks()
                self.view.set_range(peak.audition_range.start, peak.audition_range.end)
                self.status.setText(f"Peak at sample {peak.frame:,}")
                if self._operation == "play_peak":
                    self.play()
            else:
                self.status.setText("No non-silent peak")
        elif self.noise_tools.finish(result.value):
            pass
        elif isinstance(result.value, NoiseProfile):
            self.noise_profile = result.value
            if self._operation_region is not None:
                self._noise_mark = CanvasMark(
                    start=self._operation_region.start,
                    end=self._operation_region.end,
                    label="Noise profile",
                    kind="noise",
                )
                self.update_marks()
            self.status.setText("Noise profile captured")
        elif self._operation == "pops" and isinstance(result.value, tuple):
            self.pop_model.set_results(
                tuple(pop for pop in result.value if isinstance(pop, Pop))
            )
            self.pop_choices.setCurrentIndex(-1)
            self.pop_choices.setVisible(bool(self.pop_model.results))
            self.update_marks()
            self.status.setText(f"{len(self.pop_model.results)} possible pops")
            self.commands.show_pops()
        elif isinstance(result.value, Path) and self._operation == "spectrogram":
            self.status.setText("Saved spectrogram: " + str(result.value))
        elif isinstance(result.value, QImage) and self._operation == "copy_view":
            if not self._closing:
                QApplication.clipboard().setImage(result.value)
                self.status.setText("Audio view copied to the clipboard.")
        elif isinstance(result.value, SavedAudio):
            if self.document and self._save_audio and not self._save_selection:
                self.document.saved(
                    self._save_audio, result.value.path, result.value.sha256
                )
            self._save_audio = None
            self.status.setText("Saved and checked: " + str(result.value.path))
            if result.value.cleanup_warning:
                self.status.setText(
                    self.status.text() + "\n" + result.value.cleanup_warning
                )
                if self._close_after_save:
                    self._close_after_save = False
                    self._cancel_parent_close()
            elif self._close_after_save:
                self._closing = True
        self.refresh()
        self._settled()

    def show_preview(self, edit: Edit) -> None:
        self.preview = edit
        self.noise_tools.reset()
        if self._operation_region is not None:
            self._preview_mark = CanvasMark(
                start=self._operation_region.start,
                end=self._operation_region.end,
                label=edit.label + " preview",
                kind="preview",
                channels=self._operation_channels,
            )
        self.view.set_audio(edit.after)
        self.update_marks()
        self.status.setText("Preview ready")

    def _preview_initial_effect(self) -> None:
        effect, self.initial_effect = self.initial_effect, None
        if effect is None or self.working():
            return
        assert self.document is not None

        # Requested repair ranges describe the original file. UI selection
        # clamping must not turn a stale or empty range into whole-file editing.
        selected = self.initial_selection
        if selected is not None and (
            not selected.frames
            or selected.start < 0
            or selected.end > self.document.snapshot.frames
        ):
            self.status.setText(
                "The requested processing range is empty or outside this file. "
                "Select the audio to process."
            )
            return

        self.commands.preview_effect(self.initial_effect_name, effect)

    def update_marks(self) -> None:
        marks = [
            CanvasMark(
                start=pop.region.start,
                end=pop.region.end,
                label="Possible pop",
                kind="pop",
                channels=1 << pop.channel,
            )
            for pop in self.pop_model.results
        ]
        marks.extend(
            mark
            for mark in (self._inspection_mark, self._noise_mark, self._preview_mark)
            if mark is not None
        )
        self.view.canvas.set_marks(tuple(marks))

    def _cancel_parent_close(self) -> None:
        parent = self.parentWidget()
        while parent is not None:
            callback = getattr(parent, "show_cleanup_problem", None)
            if callback is not None:
                callback(self)
                return
            parent = parent.parentWidget()

    def reject(self) -> None:
        if self._close_after_save and self.runner.busy:
            return
        if self._dismissed or self._closing:
            self._settled()
            return
        if self.document and self.document.modified and not self.read_only:
            choice = QMessageBox.question(
                self,
                "Unsaved Audio",
                "Save changes before closing?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save,
            )
            if choice == QMessageBox.StandardButton.Cancel:
                self._cancel_parent_close()
                return
            if choice == QMessageBox.StandardButton.Save:
                if self.runner.busy or self.preview:
                    self.status.setText("Finish or discard the preview before saving.")
                    self._cancel_parent_close()
                    return
                self._close_after_save = True
                self.save_file()
                if not self.runner.busy:
                    self._close_after_save = False
                    self._cancel_parent_close()
                return
        self._closing = True
        self.commands.close_results()
        self.runner.cancel()
        self.stop()
        self.view.shutdown()
        self._settled()

    def _settled(self) -> None:
        if self._dismissed:
            return
        if not self.playback.busy and self.playback.state != PlaybackState.PAUSED:
            self._playing = None
            self._playhead_animation.stop()
            self.view.canvas.playhead = None
        if self._closing and not self.runner.busy:
            self.stop()
            if self.view.shutdown() and (
                self._playing is None or not self.playback.busy
            ):
                self.done(self.DialogCode.Rejected)
        self.refresh()

    def done(self, result: int) -> None:
        if self._dismissed or self._shutting_output:
            return
        if not self._closing:
            self.reject()
            return
        if self.busy or (self._playing is not None and self.playback.busy):
            return
        if self._owns_playback_service:
            # shutdown() emits playback signals synchronously. Ignore re-entry
            # until it returns, then wait asynchronously for its output thread.
            self._shutting_output = True
            closed = self.playback.shutdown()
            self._shutting_output = False
            if not closed:
                QTimer.singleShot(20, self._settled)
                return

        if not self._dismissed:
            self._dismissed = True
            self.worker_progress.stop()
            self._playhead_animation.stop()
            self.transport.shutdown()
            self.playback.changed.disconnect(self.playback_changed)
            self.playback.position_changed.disconnect(self.playback_position_changed)
            self.playback.idle.disconnect(self._settled)
            self.playback.error.disconnect(self.playback_error)
            self.document = None
            self.preview = None
            self.noise_tools.reset()
            self._save_audio = None
        super().done(result)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.reject()
        if self._dismissed:
            event.accept()
        else:
            event.ignore()
