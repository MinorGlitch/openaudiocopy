"""Authoring controls submit immutable jobs; preparation and recording run off Qt."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QMenuBar,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.cue_text import CdTextChoices, CdTextSelectionRequired
from openaudiocopy.application.writing.cue import (
    open_cue_text,
    render_project_cue,
    save_project_cue,
)
from openaudiocopy.application.writing.layout import append_files
from openaudiocopy.application.writing.progress import ProgressThrottle
from openaudiocopy.application.writing.project import OpenProject, open_cue
from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.application.writing.storage import load_project, save_project
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.disc_metadata.text_codes import language_name
from openaudiocopy.core.writing.codes import code_issues, validate_codes
from openaudiocopy.core.writing.devices import (
    Recorder,
    RecorderCorrections,
    WritableMedia,
    WriteCompletionAction,
    WriteOptions,
    WriteProgress,
)
from openaudiocopy.core.writing.model import plan_disc
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

from .dialogs import (
    CueEditorDialog,
    DiscInformationDialog,
    WriteOptionsDialog,
    WriteProgressDialog,
    cd_time,
)
from .job import notify_written
from .layout import DiscLayoutView
from .track import IndexDialog, TrackDialog


class WritingWindow(TaskDialog):
    progress_changed = Signal(object)

    def __init__(self, service: WritingService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Window)
        self.setWindowTitle("CD Layout Editor")
        self.resize(1000, 720)
        self.service = service
        self.opened: OpenProject | None = None
        self.media: WritableMedia | None = None
        self.last_result: WriteResult | None = None
        self.completion = WriteCompletionAction.LEAVE
        self.beep = False
        self.recorder_labels: dict[str, str] = {}
        self.operation = ""
        self.corrections: Callable[
            [Recorder, CancellationToken], RecorderCorrections
        ] = lambda *_: RecorderCorrections()
        self.default_copy_permitted = True
        self.uppercase = False
        self.include_artist = False
        self._pending: Callable[[object], None] = lambda _: None
        # Closing was asked for while a disc was recording; it waits for the
        # answer to the stop-writing question.
        self._close_after_cancel = False

        self.cue_path: Path | None = None
        self.cue_editor: CueEditorDialog | None = None
        self._rows: list[tuple[int, int]] = []
        self.menu_actions: dict[str, QAction] = {}
        self.information = DiscInformationDialog(self)
        self.title = self.information.title
        self.performer = self.information.performer
        self.composer = self.information.composer
        self.catalog = self.information.catalog
        self.write_options = WriteOptionsDialog(self)
        self.speed = self.write_options.speed
        self.write_offset = self.write_options.write_offset
        self.read_offset = self.write_options.read_offset
        self.simulate = self.write_options.simulate
        self.verify = self.write_options.verify
        self.overread = self.write_options.overread
        self.cdtext = self.write_options.cdtext
        self.codes = self.write_options.codes
        self.write = self.write_options.write
        self.write_progress = WriteProgressDialog(self)
        self.progress = self.write_progress.progress
        self.cancel = self.write_progress.cancel

        self.new = QPushButton("New")
        self.add = QPushButton("Add tracks…")
        self.open_button = QPushButton("Load CUE / project…")
        self.save_cue = QPushButton("Save CUE…")
        self.save = QPushButton("Save project…", self)
        self.save.hide()
        self.remove = QPushButton("Remove")
        self.up = QPushButton("Move up")
        self.down = QPushButton("Move down")
        self.properties = QPushButton("Edit…")
        self.disc_properties = QPushButton("CD information…")
        self.write_layout = QPushButton("Write CD…")
        self.close_button = QPushButton("Close")
        self.cue_encoding = QComboBox()
        self.cue_encoding.addItem("Unicode (automatic)", "auto")
        self.cue_encoding.addItem("Windows-1252", "cp1252")
        self.recorder = QComboBox()
        self.refresh = QPushButton("Refresh")
        self.virtual_disc_button = QPushButton("Virtual disc…")
        self.virtual_disc_button.hide()
        self.erase = QPushButton("Erase CD-RW…", self)
        self.erase.hide()
        self.media_label = QLabel("No recorder selected")
        self.media_label.setTextFormat(Qt.TextFormat.PlainText)
        self.overview = DiscLayoutView()
        self.position = QLabel("Track: —    Index: —    Time: —")
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ("Track", "Title", "Index", "Start", "Length", "Source", "Flags")
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.table.horizontalHeader().setSectionResizeMode(
            5, QHeaderView.ResizeMode.Stretch
        )
        for column, width in ((0, 55), (2, 55), (3, 90), (4, 90), (6, 65)):
            self.table.setColumnWidth(column, width)
        self.table.verticalHeader().hide()
        self.table.setMinimumHeight(170)
        self.sources = QTableWidget(0, 3)
        self.sources.setHorizontalHeaderLabels(("File", "Length", "Location"))
        self.sources.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.sources.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sources.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        self.sources.setColumnWidth(0, 250)
        self.sources.setColumnWidth(1, 90)
        self.sources.setMinimumHeight(115)
        self.sources.verticalHeader().hide()
        self.length = QLabel("No tracks")
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setMaximumHeight(self.fontMetrics().height() + 6)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)
        layout.setMenuBar(self._menus())
        recorder_row = QHBoxLayout()
        recorder_row.addWidget(QLabel("Use CD-R drive"))
        recorder_row.addWidget(self.recorder, 1)
        recorder_row.addWidget(self.refresh)
        recorder_row.addWidget(self.virtual_disc_button)
        layout.addLayout(recorder_row)
        layout.addWidget(self.media_label)
        files = QHBoxLayout()
        for button in (self.new, self.add, self.open_button, self.save_cue):
            files.addWidget(button)
        files.addStretch()
        files.addWidget(QLabel("CUE text"))
        files.addWidget(self.cue_encoding)
        layout.addLayout(files)
        graph_heading = QHBoxLayout()
        graph_heading.addWidget(QLabel("Graphical CD Layout"))
        graph_heading.addStretch()
        graph_heading.addWidget(self.position)
        layout.addLayout(graph_heading)
        layout.addWidget(self.overview)
        split = QSplitter(Qt.Orientation.Vertical)
        for title, table in (("CD Layout", self.table), ("Used Files", self.sources)):
            section = QWidget()
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(0, 0, 0, 0)
            section_layout.addWidget(QLabel(title))
            section_layout.addWidget(table, 1)
            split.addWidget(section)
        split.setSizes([270, 150])
        layout.addWidget(split, 1)
        tracks = QHBoxLayout()
        for button in (
            self.properties,
            self.remove,
            self.up,
            self.down,
            self.disc_properties,
        ):
            tracks.addWidget(button)
        tracks.addStretch()
        tracks.addWidget(self.length)
        layout.addLayout(tracks)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.write_layout)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)

        self.add.clicked.connect(self._add_files)
        self.open_button.clicked.connect(self._open_project)
        self.save.clicked.connect(self._save_project)
        self.save_cue.clicked.connect(self._save_cue)
        self.new.clicked.connect(self._new)
        self.properties.clicked.connect(self._properties)
        self.disc_properties.clicked.connect(self._disc_information)
        self.table.cellDoubleClicked.connect(lambda *_: self._properties())
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.overview.selected.connect(self._select_index)
        self.remove.clicked.connect(self._remove)
        self.up.clicked.connect(lambda: self._move(-1))
        self.down.clicked.connect(lambda: self._move(1))
        self.refresh.clicked.connect(self.discover)
        self.recorder.currentIndexChanged.connect(self.inspect)
        self.write_layout.clicked.connect(self._show_write_options)
        self.write.clicked.connect(self.start_write)
        self.erase.clicked.connect(self._erase)
        self.write_progress.cancel_requested.connect(self._cancel)
        self.write_progress.cancel_declined.connect(self._cancel_declined)
        self.close_button.clicked.connect(self.reject)
        self.progress_changed.connect(self._progress)
        self._controls()

    def reject(self) -> None:
        # Closing this window stops its job. While a disc is recording, that
        # needs the same confirmation as the Cancel button.
        if self.busy and self.write_progress.recording:
            self._close_after_cancel = True
            self.write_progress.request_cancel()
            return
        super().reject()

    def done(self, result: int) -> None:
        if self.busy:
            self.reject()
            return
        self._closing = True
        self.write_options.reject()
        self.write_progress.reject()
        if self.cue_editor is not None:
            self.cue_editor.reject()
        super().done(result)

    def _menus(self) -> QMenuBar:
        bar = QMenuBar(self)
        file = bar.addMenu("File")
        layout = bar.addMenu("Layout")
        recorder = bar.addMenu("CD-R")
        assert file is not None and layout is not None and recorder is not None

        def add(
            menu: QMenu,
            key: str,
            text: str,
            callback: Callable[[], None],
            shortcut: str = "",
        ) -> None:
            action = menu.addAction(text)
            assert action is not None
            action.triggered.connect(lambda _checked=False: callback())
            if shortcut:
                action.setShortcut(QKeySequence(shortcut))
            self.menu_actions[key] = action

        add(file, "new", "New CUE Sheet", self._new, "Ctrl+N")
        add(file, "open", "Load CUE Sheet / Project…", self._open_project, "Ctrl+O")
        add(file, "save_cue", "Save CUE Sheet…", self._save_cue, "Ctrl+S")
        add(file, "edit_cue", "Edit CUE Sheet…", self._edit_cue)
        add(file, "save_project", "Save Project…", self._save_project, "Ctrl+Shift+S")
        file.addSeparator()
        add(file, "close", "Close", self.reject, "Ctrl+W")
        add(layout, "append", "Append Files as New Tracks…", self._add_files)
        add(
            layout,
            "append_pregaps",
            "Append Files as New Tracks (INDEX 00 + 01)…",
            lambda: self._add_files(mode="pregaps"),
        )
        add(
            layout,
            "append_indices",
            "Append Files as New Indices…",
            lambda: self._add_files(mode="indices"),
        )
        add(layout, "append_gap", "Add 2 Second Gap on Append", lambda: None)
        self.menu_actions["append_gap"].setCheckable(True)
        layout.addSeparator()
        add(layout, "edit", "Edit Selected Track / Index…", self._properties)
        add(layout, "remove", "Delete Selected Track / Index", self._remove)
        add(layout, "up", "Move Track Up", lambda: self._move(-1))
        add(layout, "down", "Move Track Down", lambda: self._move(1))
        layout.addSeparator()
        add(layout, "information", "Edit CD Information…", self._disc_information)
        add(recorder, "media", "Display CD-R Information…", self._media_information)
        add(recorder, "write", "Write CD…", self._show_write_options)
        add(recorder, "erase", "Erase CD-RW…", self._erase)
        return bar

    def run(
        self,
        name: str,
        operation: Callable[[CancellationToken], object],
        accept: Callable[[object], None] = lambda _: None,
    ) -> None:
        if self.busy or self._closing:
            return
        self.operation = name
        self._pending = accept
        self.status.setText(name)
        self.runner.start(operation)
        self._controls()

    def task_finished(self, result: TaskResult) -> None:
        accept = self._pending
        self._pending = lambda _: None
        self._close_after_cancel = False
        success = not result.error and not result.cancelled
        if result.error:
            self.status.setText(result.error)
        elif result.cancelled:
            self.status.setText("Cancelled")
        else:
            try:
                accept(result.value)
            except (ValueError, OSError) as error:
                success = False
                self.status.setText(str(error))
        if self.cue_editor is not None and self.cue_editor.isVisible():
            self.cue_editor.set_busy(False)
            if result.error:
                self.cue_editor.error.setText(result.error)
        if self.write_progress.running:
            if isinstance(result.value, WriteResult):
                success = success and (result.value.written or result.value.simulated)
            self.write_progress.finish(
                self.status.text(),
                success=success,
                write_result=result.value
                if isinstance(result.value, WriteResult)
                else None,
            )
        self.status.setToolTip(self.status.text())
        self._controls()

    def _controls(self) -> None:
        idle = not self.busy and not self._closing
        selected = self.table.currentRow() >= 0
        for widget in (
            self.new,
            self.add,
            self.open_button,
            self.cue_encoding,
            self.title,
            self.performer,
            self.composer,
            self.catalog,
            self.recorder,
            self.refresh,
            self.virtual_disc_button,
            self.speed,
            self.write_offset,
            self.read_offset,
            self.simulate,
            self.verify,
            self.overread,
            self.cdtext,
            self.codes,
            self.table,
        ):
            widget.setEnabled(idle)
        for button in (self.remove, self.up, self.down, self.properties):
            button.setEnabled(idle and selected)
        self.save.setEnabled(idle and self.opened is not None)
        self.write.setEnabled(
            idle
            and self.opened is not None
            and self.media is not None
            and self.media.blank
        )
        self.erase.setEnabled(idle and self.media is not None and self.media.erasable)
        self.cancel.setEnabled(self.busy)
        self.write_layout.setEnabled(self.write.isEnabled())
        self.save_cue.setEnabled(idle and self.opened is not None)
        self.disc_properties.setEnabled(idle and self.opened is not None)
        for key, action in self.menu_actions.items():
            enabled = idle
            if key in (
                "save_cue",
                "save_project",
                "edit_cue",
                "information",
                "append_indices",
            ):
                enabled = enabled and self.opened is not None
            elif key in ("edit", "remove", "up", "down"):
                enabled = enabled and selected
            elif key == "write":
                enabled = self.write.isEnabled()
            elif key == "erase":
                enabled = self.erase.isEnabled()
            elif key == "media":
                enabled = enabled and self.media is not None
            elif key == "close":
                enabled = True
            action.setEnabled(enabled)

    def _cancel(self) -> None:
        if self._close_after_cancel:
            self._close_after_cancel = False
            super().reject()
        else:
            self.runner.cancel()
        self.status.setText(
            "Stopping after the recorder finishes its current operation…"
        )
        self.cancel.setEnabled(False)

    def _cancel_declined(self) -> None:
        if not self._close_after_cancel:
            return
        self._close_after_cancel = False

        # The application may be closing its document windows. Writing goes on,
        # so that close must stop asking this window to end.
        keep_open = getattr(self.parentWidget(), "show_cleanup_problem", None)
        if callable(keep_open):
            keep_open(self)

    def _progress(self, value: WriteProgress) -> None:
        self.write_progress.update_progress(value)
        self.status.setText(value.stage.value)

    def _show_write_options(self) -> None:
        if self.busy or self._closing or self.media is None:
            return
        try:
            plan = plan_disc(self._project().project)
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.write_options.describe(self.media, plan.lead_out)
        self.write_options.open()

    def _disc_information(self) -> None:
        if self.busy or self.opened is None:
            return
        fields = (self.title, self.performer, self.composer, self.catalog)
        before = tuple(field.text() for field in fields)
        accepted = self.information.exec() == QDialog.DialogCode.Accepted
        if accepted and not self._closing:
            try:
                self.set_project(self._project())
                return
            except ValueError as error:
                self.status.setText(str(error))
        for field, value in zip(fields, before, strict=True):
            field.setText(value)

    def _media_information(self) -> None:
        if self.media is None or self.busy:
            return
        media = self.media
        lines = [
            media.recorder.name,
            f"Disc: {media.kind}",
            f"State: {'Blank' if media.blank else 'Recorded'}",
            f"Capacity: {cd_time(media.capacity)}",
            f"Erasable: {'Yes' if media.erasable else 'No'}",
        ]
        QMessageBox.information(self, "CD-R Information", "\n".join(lines))

    def _selected_track(self) -> int:
        row = self.table.currentRow()
        return self._rows[row][0] if 0 <= row < len(self._rows) else -1

    def _select_index(self, track: int, index: int) -> None:
        if (track, index) in self._rows:
            self.table.selectRow(self._rows.index((track, index)))

    def _selection_changed(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            track, index = self._rows[row]
            position = self.table.item(row, 3)
            assert position is not None
            self.position.setText(
                f"Track: {track + 1:02d}    Index: {index:02d}    "
                f"Time: {position.text()}"
            )
            self.overview.select(track, index)
        self._controls()

    def _project(self) -> OpenProject:
        if self.opened is None:
            raise ValueError("Add audio tracks first")
        project = replace(
            self.opened.project,
            title=self.title.text(),
            performer=self.performer.text(),
            composer=self.composer.text(),
            catalog=self.catalog.text(),
        )
        plan_disc(project)
        return replace(self.opened, project=project)

    def set_project(self, opened: object) -> None:
        assert isinstance(opened, OpenProject)
        plan = plan_disc(opened.project)
        self.opened = opened
        self.title.setText(opened.project.title)
        self.performer.setText(opened.project.performer)
        self.composer.setText(opened.project.composer)
        self.catalog.setText(opened.project.catalog)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self._rows.clear()
        source_names = {
            source.name: source.audio.path.name for source in opened.sources
        }
        for row, track in enumerate(plan.tracks):
            points = [(1, track.index_one), *enumerate(track.indices, 2)]
            if track.metadata.pregap or track.metadata.index_one:
                start = track.start + (150 if row == 0 else 0)
                points.insert(0, (0, start))
            flags = []
            if track.metadata.pre_emphasis:
                flags.append("PRE")
            if track.metadata.copy_permitted:
                flags.append("DCP")
            source = ", ".join(
                dict.fromkeys(
                    source_names[piece.source]
                    for piece in track.metadata.audio
                    if piece.source is not None
                )
            )
            for position, (index, start) in enumerate(points):
                end = (
                    points[position + 1][1] if position + 1 < len(points) else track.end
                )
                values = (
                    f"{track.number:02d}",
                    track.metadata.title,
                    f"{index:02d}",
                    cd_time(start),
                    cd_time(end - start),
                    source,
                    " · ".join(flags),
                )
                table_row = self.table.rowCount()
                self.table.insertRow(table_row)
                self._rows.append((row, index))
                for column, value in enumerate(values):
                    self.table.setItem(table_row, column, QTableWidgetItem(value))
        self.table.blockSignals(False)
        self.sources.setRowCount(len(opened.sources))
        for row, source in enumerate(opened.sources):
            values = (
                source.audio.path.name,
                cd_time((source.frames + 587) // 588),
                str(source.audio.path.parent),
            )
            for column, value in enumerate(values):
                self.sources.setItem(row, column, QTableWidgetItem(value))
        self.overview.set_plan(plan)
        self.position.setText("Track: —    Index: —    Time: —")
        self.length.setText(f"{len(plan.tracks)} tracks · {cd_time(plan.lead_out)}")
        notices = list(opened.notices)
        notices.extend(code_issues(opened.project))
        if any(track.padding_frames for track in plan.tracks):
            notices.append("Track endings will be padded to whole CD sectors.")
        self.status.setText("\n".join(notices))
        self._controls()

    def _new(self) -> None:
        self.opened = None
        self.cue_path = None
        self._rows.clear()
        self.overview.set_plan(None)
        self.sources.setRowCount(0)
        self.table.setRowCount(0)
        for field in (self.title, self.performer, self.composer, self.catalog):
            field.clear()
        self.length.setText("No tracks")
        self.status.clear()
        self._controls()

    def _add_files(
        self, *, mode: Literal["tracks", "pregaps", "indices"] = "tracks"
    ) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add audio", "", "Audio (*.wav *.flac *.mp3 *.m4a *.opus)"
        )
        if not paths or self._closing:
            return
        try:
            current = self._project() if self.opened else None
        except ValueError as error:
            self.status.setText(str(error))
            return

        add_gap = self.menu_actions["append_gap"].isChecked()
        copy_permitted = self.default_copy_permitted

        def load(cancel: CancellationToken) -> OpenProject:
            return append_files(
                current,
                tuple(Path(path) for path in paths),
                cancel,
                mode=mode,
                add_gap=add_gap,
                copy_permitted=copy_permitted,
            )

        self.run("Opening audio…", load, self.set_project)

    def _open_project(self) -> None:
        name, _ = QFileDialog.getOpenFileName(
            self, "Open disc project", "", "Disc project (*.oacdisc *.cue)"
        )
        if name and not self._closing:
            path = Path(name)
            encoding = str(self.cue_encoding.currentData())
            self._load_project(path, encoding=encoding)

    def _load_project(
        self, path: Path, *, encoding: str, cdtext_block: int | None = None
    ) -> None:
        def load(token: CancellationToken) -> OpenProject | CdTextChoices:
            if path.suffix.lower() != ".cue":
                return load_project(path, token)
            try:
                return open_cue(
                    path, token, encoding=encoding, cdtext_block=cdtext_block
                )
            except CdTextSelectionRequired as error:
                return error.choices

        def opened(value: object) -> None:
            if not isinstance(value, CdTextChoices):
                self.set_project(value)
                self.cue_path = path if path.suffix.lower() == ".cue" else None
                return
            choices = tuple(
                f"{language_name(block.language)} · {block.number + 1}"
                for block in value.blocks
            )
            selected, accepted = QInputDialog.getItem(
                self, "Import CD-Text", "Language", choices, editable=False
            )
            if accepted and not self._closing:
                self._load_project(
                    path,
                    encoding=encoding,
                    cdtext_block=value.blocks[choices.index(selected)].number,
                )

        self.run("Opening project…", load, opened)

    def _save_project(self) -> None:
        try:
            opened = self._project()
        except ValueError as error:
            self.status.setText(str(error))
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "Save disc project", "disc.oacdisc", "Disc project (*.oacdisc)"
        )
        if name and not self._closing:
            self.run(
                "Saving project…",
                lambda token: save_project(opened, Path(name), token),
                lambda _: self.status.setText("Project saved"),
            )

    def _cue_location(self) -> Path:
        if self.cue_path is not None:
            return self.cue_path
        if self.opened is not None and self.opened.sources:
            return self.opened.sources[0].audio.path.parent / "layout.cue"
        return Path.cwd() / "layout.cue"

    def _save_cue(self) -> None:
        if self.busy or self._closing:
            return
        try:
            opened = self._project()
        except ValueError as error:
            self.status.setText(str(error))
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "Save CUE Sheet", str(self._cue_location()), "CUE sheets (*.cue)"
        )
        if not name or self._closing:
            return
        path = Path(name)

        def saved(value: object) -> None:
            assert isinstance(value, Path)
            self.cue_path = value
            self.status.setText("CUE sheet saved")

        self.run(
            "Saving CUE sheet…",
            lambda token: save_project_cue(opened, path, token),
            saved,
        )

    def _edit_cue(self) -> None:
        if self.busy or self._closing:
            return
        if self.cue_editor is not None and self.cue_editor.isVisible():
            self.cue_editor.raise_()
            return
        try:
            opened = self._project()
        except ValueError as error:
            self.status.setText(str(error))
            return
        path = self._cue_location()

        def edit(value: object) -> None:
            assert isinstance(value, str)
            dialog = CueEditorDialog(value, self)
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            self.cue_editor = dialog

            def apply(text: str) -> None:
                if self.busy or self._closing:
                    return
                dialog.error.clear()
                dialog.set_busy(True)

                def loaded(result: object) -> None:
                    if self.cue_editor is dialog and dialog.isVisible():
                        self.set_project(result)
                        self.cue_path = path
                        dialog.accept()

                self.run(
                    "Checking CUE sheet…",
                    lambda token: open_cue_text(text, path, token),
                    loaded,
                )

            def closed() -> None:
                if self.cue_editor is dialog:
                    if self.busy:
                        self.runner.cancel()
                    self.cue_editor = None

            dialog.apply_requested.connect(apply)
            dialog.rejected.connect(closed)
            dialog.show()

        self.run(
            "Preparing CUE sheet…",
            lambda token: render_project_cue(opened, path, token),
            edit,
        )

    def _properties(self) -> None:
        row = self._selected_track()
        if self.busy or self.opened is None or row < 0:
            return
        try:
            current = self._project()
            index = self._rows[self.table.currentRow()][1]
            if index == 1:
                dialog = TrackDialog(current.project.tracks[row], self, first=row == 0)
            else:
                dialog = IndexDialog(current.project.tracks[row], index, self)
            if dialog.exec() != QDialog.DialogCode.Accepted or self._closing:
                return
            tracks = list(current.project.tracks)
            tracks[row] = dialog.result_track
            self.set_project(
                replace(current, project=replace(current.project, tracks=tuple(tracks)))
            )
            self._select_index(row, 1)
        except ValueError as error:
            self.status.setText(str(error))

    def _remove(self) -> None:
        row = self._selected_track()
        if self.opened is None or row < 0:
            return
        index = self._rows[self.table.currentRow()][1]
        if index != 1:
            try:
                current = self._project()
                tracks = list(current.project.tracks)
                track = tracks[row]
                if index == 0:
                    tracks[row] = replace(track, index_one=0, pregap=0)
                else:
                    tracks[row] = replace(
                        track,
                        indices=track.indices[: index - 2] + track.indices[index - 1 :],
                    )
                self.set_project(
                    replace(
                        current, project=replace(current.project, tracks=tuple(tracks))
                    )
                )
                self._select_index(row, 1)
            except ValueError as error:
                self.status.setText(str(error))
            return
        if len(self.opened.project.tracks) == 1:
            self._new()
            return
        try:
            current = self._project()
            tracks = current.project.tracks
            self.set_project(
                replace(
                    current,
                    project=replace(
                        current.project, tracks=tracks[:row] + tracks[row + 1 :]
                    ),
                )
            )
        except ValueError as error:
            self.status.setText(str(error))

    def _move(self, distance: int) -> None:
        row = self._selected_track()
        if self.opened is None or not 0 <= row + distance < len(
            self.opened.project.tracks
        ):
            return
        try:
            current = self._project()
            tracks = list(current.project.tracks)
            tracks[row], tracks[row + distance] = tracks[row + distance], tracks[row]
            self.set_project(
                replace(current, project=replace(current.project, tracks=tuple(tracks)))
            )
            self._select_index(row + distance, 1)
        except ValueError as error:
            self.status.setText(str(error))

    def discover(self) -> None:
        self.run("Finding recorders…", self.service.discover, self._recorders)

    def _recorders(self, value: object) -> None:
        assert isinstance(value, tuple)
        self.recorder.blockSignals(True)
        self.recorder.clear()
        for recorder in value:
            self.recorder.addItem(
                self.recorder_labels.get(recorder.identifier, recorder.name), recorder
            )
        self.recorder.blockSignals(False)
        self.media = None
        # TaskRunner has settled, but defer until this completion handler returns.

        QTimer.singleShot(0, self, self.inspect)

    def inspect(self) -> None:
        if self.busy or self._closing:
            return
        recorder = self.recorder.currentData()
        self.media = None
        self._controls()
        if isinstance(recorder, Recorder):

            def inspect(
                token: CancellationToken,
            ) -> tuple[WritableMedia, RecorderCorrections]:
                corrections = self.corrections(recorder, token)
                return self.service.inspect(recorder, token), corrections

            self.run("Checking disc…", inspect, self._inspection)

    def _inspection(self, value: object) -> None:
        assert isinstance(value, tuple)
        media, corrections = value
        assert isinstance(corrections, RecorderCorrections)
        assert isinstance(media, WritableMedia)
        self.write_offset.setValue(corrections.write)
        self.read_offset.setValue(corrections.read)
        self.completion = corrections.completion
        self._media(media)

    def _media(self, value: object) -> None:
        assert isinstance(value, WritableMedia)
        self.media = value
        self.speed.clear()
        self.speed.addItem("Recorder default", 0)
        for rate in value.speeds:
            self.speed.addItem(f"{rate / 176.4:.1f}×", rate)
        self.media_label.setText(
            f"{value.kind} · {'Blank' if value.blank else 'Recorded'} · "
            f"{value.capacity / 4500:.1f} min"
        )
        self.status.clear()

    def start_write(self) -> None:
        if self.busy or self._closing or self.media is None:
            return
        try:
            opened = self._project()
            options = WriteOptions(
                speed_kbps=self.speed.currentData(),
                simulate=self.simulate.isChecked(),
                verify=self.verify.isChecked(),
                write_offset=self.write_offset.value(),
                cd_text=self.cdtext.isChecked(),
                codes=self.codes.isChecked(),
                overread=self.overread.isChecked(),
                uppercase=self.uppercase,
                include_artist=self.include_artist,
                completion=self.completion,
            )
            if options.codes:
                validate_codes(opened.project)
        except ValueError as error:
            self.status.setText(str(error))
            self.write_options.error.setText(str(error))
            return
        self.write_options.accept()
        self.last_result = None
        self.write_progress.begin(simulated=options.simulate)
        media = self.media
        correction = self.read_offset.value()
        progress = ProgressThrottle(self.progress_changed.emit)
        self.run(
            "Preparing audio…",
            lambda token: self.service.write(
                opened,
                media,
                options,
                token,
                progress,
                read_correction=correction,
            ),
            self._written,
        )

    def _written(self, value: object) -> None:
        assert isinstance(value, WriteResult)
        notify_written(value, enabled=self.beep, closing=self._closing)
        self.last_result = value
        self.progress.setRange(0, 1000)
        self.progress.setValue(1000 if value.written or value.simulated else 0)
        lines = [value.status]
        if value.written:
            lines.append(f"Read-back: {value.verification_status}")
            if value.completion_status != "Not requested":
                lines.append(value.completion_status)
        if value.error:
            lines.append(value.error)
        lines.extend(value.warnings)
        lines.extend(value.notes)
        if value.report:
            lines.append(f"Report: {value.report}")
        self.status.setText("\n".join(lines))
        if not value.simulated:
            # Partial writes also consume media. Refresh before another command.
            self.media = None
            self.media_label.setText("Refresh to check the recorded disc")

    def _erase(self) -> None:
        if self.media is None or self.busy:
            return
        answer = QMessageBox.question(
            self,
            "Erase CD-RW",
            "Erase all contents of this CD-RW?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes or self._closing:
            return
        media = self.media
        self.write_progress.begin("Erase CD-RW")
        self.run(
            "Erasing…",
            lambda token: self.service.erase(media, token, self.progress_changed.emit),
            self._erased,
        )

    def _erased(self, _: object) -> None:
        self.media = None
        self.status.setText("CD-RW erased. Refresh to inspect it.")
        self.progress.setRange(0, 1000)
        self.progress.setValue(1000)
