"""Authoring controls submit immutable jobs; preparation and recording run off Qt."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QItemSelectionModel, Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenuBar,
    QMessageBox,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.cue_text import CdTextChoices, CdTextSelectionRequired
from openaudiocopy.application.writing.cue import (
    open_cue_text,
    render_project_cue,
    save_project_cue,
)
from openaudiocopy.application.writing.index_edit import index_rows
from openaudiocopy.application.writing.layout import (
    AppendedFiles,
    RejectedFile,
    append_readable_files,
)
from openaudiocopy.application.writing.progress import ProgressThrottle
from openaudiocopy.application.writing.project import OpenProject, open_cue
from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.application.writing.storage import load_project, save_project
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.disc_metadata.text_codes import language_name
from openaudiocopy.core.shortcuts import Scope
from openaudiocopy.core.writing.cd_text import check_cd_text_size
from openaudiocopy.core.writing.codes import code_issues, validate_codes
from openaudiocopy.core.writing.devices import (
    CapacityTest,
    Recorder,
    RecorderCorrections,
    WritableMedia,
    WriteCompletionAction,
    WriteOptions,
    WriteProgress,
)
from openaudiocopy.core.writing.disc_types import (
    DiscType,
    merge_disc_types,
    save_disc_type,
)
from openaudiocopy.core.writing.editing import move_tracks, place_tracks, remove_points
from openaudiocopy.core.writing.model import plan_disc
from openaudiocopy.devices.writing.disc_types import (
    EAC_MAX_RECORDS,
    EAC_RECORD,
    DiscTypeStore,
    read_eac_disc_types,
)
from openaudiocopy.ui.beginner import beginner_menus
from openaudiocopy.ui.icons import icon
from openaudiocopy.ui.shortcuts import bind_shortcuts
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

from .dialogs import (
    CueEditorDialog,
    DiscInformationDialog,
    WriteOptionsDialog,
    WriteProgressDialog,
    cd_time,
)
from .disc_information import CapacityDialog, CdrInformationDialog
from .index_edit import IndexEditDialog
from .job import notify_written
from .layout import DiscLayoutView, LayoutTable
from .limits import ask_write_limits, saved_disc_type
from .menus import LAYOUT_MENUS
from .track import TrackDialog

# EAC's layout editor messages, in its wording.
NEW_LAYOUT = (
    "Creating a new layout will delete the current layout!\n\n"
    "Do you really want to continue?"
)
LOAD_LAYOUT = (
    "Loading a CUE sheet will delete the current layout!\n\n"
    "Do you really want to continue?"
)
LEAVE_UNSAVED = (
    "Are you sure that you want to leave without saving the current CUE sheet?"
)
ERASE_DISC = (
    "Erasing this CD-RW will delete all data on it!\n\nDo you really want to continue?"
)
ERASED = "Erasing successfully finished!"
NOT_ERASED = "Errors occurred on erasing!"
NOT_ACCEPTED = "The following files were not accepted as audio source:"
ONE_STREAM = "It is only possible to move one stream!"


def _transport_button(name: str, label: str) -> QToolButton:
    button = QToolButton()
    button.setIcon(icon(name))
    button.setToolTip(label)
    button.setAccessibleName(label)
    button.setAutoRaise(True)
    return button


class WritingWindow(TaskDialog):
    progress_changed = Signal(object)
    # The layout was replaced or edited; playback of the old layout stops.
    layout_changed = Signal()
    # Busy state, selection or layout changed; controls bound from outside
    # refresh their availability.
    state_changed = Signal()
    options_requested = Signal()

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
        # An erase is running: its result gets EAC's message.
        self._erasing = False

        self.cue_path: Path | None = None
        # Saved CD-R types; the application supplies its store.
        self.disc_types: DiscTypeStore | None = None
        # Unsaved edits since the layout was created, loaded or saved.
        self.modified = False
        # Where playback starts: the selected row or the clicked graph position.
        self.cursor_sector = 0
        self.cue_editor: CueEditorDialog | None = None
        self._rows: list[tuple[int, int]] = []
        # The disc sector where each list row starts.
        self._row_starts: list[int] = []
        self.menu_actions: dict[str, QAction] = {}
        self.information = DiscInformationDialog(self)
        self.title = self.information.title
        self.performer = self.information.performer
        self.composer = self.information.composer
        self.catalog = self.information.catalog
        self.write_options = WriteOptionsDialog(self)
        self.speed = self.write_options.speed
        self.write_mode = self.write_options.write_mode
        self.verify = self.write_options.verify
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
        self.properties = QPushButton("Track properties…")
        self.disc_properties = QPushButton("CD information…")
        self.write_layout = QPushButton("Write CD…")
        self.close_button = QPushButton("Close")
        self.cue_encoding = QComboBox()
        self.cue_encoding.addItem("Unicode (automatic)", "auto")
        self.cue_encoding.addItem("Windows-1252", "cp1252")
        self.recorder = QComboBox()
        self.refresh = QPushButton("Refresh")
        self.options = QPushButton("Options...")
        self.options.setToolTip("CD-Text and copy flag options for the layout editor")
        self.virtual_disc_button = QPushButton("Virtual disc…")
        self.virtual_disc_button.hide()
        self.erase = QPushButton("Full Erase CD-RW…", self)
        self.erase.hide()
        self.media_label = QLabel("No recorder selected")
        self.media_label.setTextFormat(Qt.TextFormat.PlainText)
        self.overview = DiscLayoutView()
        self.overview_scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.overview_scroll.hide()
        self.position = QLabel("Track: —    Index: —    Time: —")
        self.play_button = _transport_button("play", "Play layout")
        self.pause_button = _transport_button("pause", "Pause")
        self.stop_button = _transport_button("stop", "Stop")
        for button in (self.play_button, self.pause_button, self.stop_button):
            button.setEnabled(False)
        self.zoom_in = _transport_button("zoom-in", "Zoom in")
        self.zoom_out = _transport_button("zoom-out", "Zoom out")

        self.table = LayoutTable(0, 8)
        self.table.setHorizontalHeaderLabels(
            (
                "Track",
                "Title",
                "Index",
                "Start",
                "Relative Position",
                "Length",
                "Source",
                "Flags",
            )
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.table.horizontalHeader().setSectionResizeMode(
            6, QHeaderView.ResizeMode.Stretch
        )
        for column, width in ((0, 55), (2, 55), (3, 90), (4, 120), (5, 90), (7, 65)):
            self.table.setColumnWidth(column, width)
        self.table.verticalHeader().hide()
        self.table.setMinimumHeight(170)
        self.sources = QTableWidget(0, 4)
        self.sources.setHorizontalHeaderLabels(("Filenr", "File", "Length", "Location"))
        self.sources.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.sources.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sources.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.Stretch
        )
        self.sources.setColumnWidth(0, 55)
        self.sources.setColumnWidth(1, 250)
        self.sources.setColumnWidth(2, 90)
        self.sources.setMinimumHeight(115)
        self.sources.verticalHeader().hide()
        self.length = QLabel("No tracks")
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        # A long path or several notices wrap within three lines rather than
        # widening the window past its buttons; the tooltip holds the rest.
        self.status.setWordWrap(True)
        self.status.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.status.setMaximumHeight(3 * self.fontMetrics().lineSpacing() + 6)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)
        layout.setMenuBar(self._menus())
        recorder_row = QHBoxLayout()
        recorder_row.addWidget(QLabel("Use CD-R drive"))
        recorder_row.addWidget(self.recorder, 1)
        recorder_row.addWidget(self.refresh)
        recorder_row.addWidget(self.options)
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
        graph_heading.addSpacing(12)
        for button in (
            self.zoom_in,
            self.zoom_out,
            self.play_button,
            self.pause_button,
            self.stop_button,
        ):
            graph_heading.addWidget(button)
        layout.addLayout(graph_heading)
        layout.addWidget(self.overview)
        layout.addWidget(self.overview_scroll)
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
        self.table.rows_dropped.connect(self._rows_dropped)
        self.overview.clicked.connect(self._graph_clicked)
        self.overview.move_requested.connect(self._move_track)
        self.overview.move_refused.connect(lambda: self._message(ONE_STREAM))
        self.overview.view_changed.connect(self._overview_scrolled)
        self.overview_scroll.valueChanged.connect(self.overview.set_view_start)
        self.zoom_in.clicked.connect(self.overview.zoom_in)
        self.zoom_out.clicked.connect(self.overview.zoom_out)
        self.options.clicked.connect(self.options_requested.emit)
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
        unsaved = not self.busy and not self._closing and self.modified
        if unsaved and not self._confirm("CD Layout Editor", LEAVE_UNSAVED):
            self._keep_open()
            return
        super().reject()

    def _keep_open(self) -> None:
        # The application may be closing its document windows; this one stays.
        keep_open = getattr(self.parentWidget(), "show_cleanup_problem", None)
        if callable(keep_open):
            keep_open(self)

    def _confirm(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(
            self,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes and not self._closing

    def _message(self, text: str) -> None:
        QMessageBox.information(self, "CD Layout Editor", text)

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
        callbacks: dict[str, Callable[[], None]] = {
            "new": self._new,
            "open": self._open_project,
            "save_cue": self._save_cue,
            "save_project": self._save_project,
            "edit_cue": self._edit_cue,
            "close": self.reject,
            "append": self._add_files,
            "append_pregaps": lambda: self._add_files(mode="pregaps"),
            "append_indices": lambda: self._add_files(mode="indices"),
            "edit": self._index_edit,
            "track_properties": self._properties,
            "remove": self._remove,
            "up": lambda: self._move(-1),
            "down": lambda: self._move(1),
            "information": self._disc_information,
            # A setting rather than an action: it is read when files are added.
            "append_gap": lambda: None,
            "write": self._show_write_options,
            "media": self._media_information,
            "capacity": self._test_capacity,
            "import_disc_types": self._import_disc_types,
            "quick_erase": self._quick_erase,
            "erase": self._erase,
        }

        for title, items in LAYOUT_MENUS:
            menu = bar.addMenu(title)
            assert menu is not None
            for item in items:
                if item is None:
                    menu.addSeparator()
                    continue

                key, text = item
                action = menu.addAction(text)
                assert action is not None
                action.triggered.connect(
                    lambda _checked=False, callback=callbacks[key]: callback()
                )
                self.menu_actions[key] = action

        self.menu_actions["append_gap"].setCheckable(True)
        bind_shortcuts(Scope.LAYOUT, self, self.menu_actions)
        beginner_menus().bind(self, self.set_beginner)
        return bar

    def set_beginner(self, beginner: bool) -> None:
        """Beginner mode's Layout menu, as EAC's: one way to append files, as
        a new track starting at index 1."""
        append = self.menu_actions["append"]
        if append.property("fullText") is None:
            append.setProperty("fullText", append.text())
        append.setText(
            "Append Files As New Track..." if beginner else append.property("fullText")
        )
        for key in ("append_pregaps", "append_indices"):
            self.menu_actions[key].setVisible(not beginner)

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
        erased, self._erasing = self._erasing, False
        if self.write_progress.running:
            if isinstance(result.value, WriteResult):
                success = success and (result.value.written or result.value.simulated)
            self.write_progress.finish(
                self.status.text(),
                success=success,
                # The capacity result has its own window.
                show_result=not (success and isinstance(result.value, CapacityTest)),
                write_result=result.value
                if isinstance(result.value, WriteResult)
                else None,
            )
        if erased and not result.cancelled:
            self._erase_result(success, result.error)
        self.status.setToolTip(self.status.text())
        self._controls()

    def _controls(self) -> None:
        idle = not self.busy and not self._closing
        selected = bool(self._selected_points())
        single = len(self._selected_rows()) == 1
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
            self.write_mode,
            self.verify,
            self.cdtext,
            self.codes,
            self.table,
            self.options,
        ):
            widget.setEnabled(idle)
        for button in (self.remove, self.up, self.down):
            button.setEnabled(idle and selected)
        self.properties.setEnabled(idle and single)
        self.save.setEnabled(idle and self.opened is not None)
        self.write.setEnabled(
            idle
            and self.opened is not None
            and self.media is not None
            and (self.media.blank or self.media.appendable)
        )
        self.erase.setEnabled(idle and self.media is not None and self.media.erasable)
        # No recorder can abort an erase, so EAC's Cancel is disabled for it.
        self.cancel.setEnabled(self.busy and not self._erasing)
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
            elif key in ("remove", "up", "down", "edit"):
                enabled = enabled and selected
            elif key == "track_properties":
                enabled = enabled and len(self._selected_tracks()) == 1
            elif key == "write":
                enabled = self.write.isEnabled()
            elif key in ("erase", "quick_erase"):
                enabled = self.erase.isEnabled()
            elif key == "media":
                enabled = enabled and self.media is not None
            elif key == "capacity":
                enabled = enabled and self._can_test_capacity()
            elif key == "import_disc_types":
                enabled = enabled and self.disc_types is not None
            elif key == "close":
                enabled = True
            action.setEnabled(enabled)
        self.state_changed.emit()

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
        self._keep_open()

    def _progress(self, value: WriteProgress) -> None:
        self.write_progress.update_progress(value)
        self.status.setText(value.stage.value)

    def _show_write_options(self) -> None:
        if self.busy or self._closing or self.media is None:
            return
        try:
            session = self.media.next_session()
            plan = plan_disc(self.current_project().project, session)
        except ValueError as error:
            self.status.setText(str(error))
            return
        self.write_options.describe(self.media, plan)
        self.write_options.open()

    def _disc_information(self) -> None:
        if self.busy or self.opened is None:
            return
        fields = (self.title, self.performer, self.composer, self.catalog)
        before = tuple(field.text() for field in fields)
        accepted = self.information.exec() == QDialog.DialogCode.Accepted
        if accepted and not self._closing:
            try:
                current = self.current_project()
                if tuple(field.text() for field in fields) != before:
                    self._edited(current)
                return
            except ValueError as error:
                self.status.setText(str(error))
        for field, value in zip(fields, before, strict=True):
            field.setText(value)

    def _media_information(self) -> None:
        if self.media is None or self.busy:
            return
        saved, problem = saved_disc_type(self.disc_types, self.media)
        if problem:
            self.status.setText(problem)
        CdrInformationDialog(self.media, self, saved=saved).open()

    def _saved_disc_types(self) -> tuple[DiscType, ...]:
        """The saved CD-R types, or none when they cannot be read."""
        if self.disc_types is None:
            return ()
        try:
            return self.disc_types.load()
        except (OSError, ValueError) as error:
            self.status.setText(f"Saved CD-R types could not be read: {error}")
            return ()

    def _save_disc_type(self, saved: DiscType) -> None:
        store = self.disc_types
        assert store is not None
        try:
            try:
                types = store.load()
            except ValueError:
                # Keep the unreadable file for inspection; start a new list.
                store.set_aside()
                types = ()
            store.save(save_disc_type(types, saved))
        except (OSError, ValueError) as error:
            self.status.setText(f"The disc type could not be saved: {error}")
            return
        self.status.setText(f"Saved this kind of disc as {saved.name}.")

    def _test_capacity(self) -> None:
        media = self.media
        if media is None or self.busy or not self._can_test_capacity():
            return
        speed = self.speed.currentData()
        self.write_progress.begin(
            "Determine CD-R Capacity", simulated=True, compact=False
        )
        self.run(
            "Testing capacity…",
            lambda token: self.service.test_capacity(
                media, speed, token, self.progress_changed.emit
            ),
            lambda value: self._capacity_tested(value, media),
        )

    def _capacity_tested(self, value: object, media: WritableMedia) -> None:
        assert isinstance(value, CapacityTest)
        self.status.setText("Capacity test finished; nothing was recorded.")
        dialog = CapacityDialog(
            value,
            media,
            self._saved_disc_types(),
            can_save=self.disc_types is not None,
            parent=self,
        )
        dialog.accepted.connect(lambda: self._save_disc_type(dialog.disc_type()))
        dialog.open()

    def _import_disc_types(self) -> None:
        store = self.disc_types
        if store is None or self.busy:
            return
        name, _ = QFileDialog.getOpenFileName(
            self,
            "Import EAC CD-R Types",
            "",
            "EAC CD-R types (CDRTYPES.DAT);;All files (*)",
        )
        if not name or self._closing:
            return
        try:
            with Path(name).open("rb") as source:
                data = source.read(EAC_RECORD.size * EAC_MAX_RECORDS + 1)
            imported = read_eac_disc_types(data)
            types = merge_disc_types(store.load(), imported.types)
            store.save(types)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Import EAC CD-R Types", str(error))
            return

        message = f"Imported {len(imported.types)} CD-R types from EAC."
        if imported.skipped:
            message += f" {imported.skipped} could not be used."
        QMessageBox.information(self, "Import EAC CD-R Types", message)

    def _can_test_capacity(self) -> bool:
        media = self.media
        return (
            media is not None
            and media.blank
            and media.kind in ("CD-R", "CD-RW")
            and media.capabilities.capacity_test is True
        )

    def _selected_rows(self) -> list[int]:
        """Selected list rows, in order."""
        model = self.table.selectionModel()
        rows = {index.row() for index in model.selectedRows()} if model else set()
        return sorted(row for row in rows if 0 <= row < len(self._rows))

    def _selected_points(self) -> set[tuple[int, int]]:
        """The selected (track, index) positions."""
        return {self._rows[row] for row in self._selected_rows()}

    def _selected_tracks(self) -> set[int]:
        return {track for track, _index in self._selected_points()}

    def _select_index(self, track: int, index: int) -> None:
        if (track, index) in self._rows:
            self.table.selectRow(self._rows.index((track, index)))

    def _select_tracks(self, tracks: set[int]) -> None:
        self._select_points({(track, 1) for track in tracks})

    def _select_points(self, points: set[tuple[int, int]]) -> None:
        rows = [row for row, point in enumerate(self._rows) if point in points]
        self.table.clearSelection()
        if not rows:
            return
        self.table.setCurrentCell(rows[0], 0)
        model = self.table.selectionModel()
        assert model is not None
        for row in rows:
            model.select(
                self.table.model().index(row, 0),
                QItemSelectionModel.SelectionFlag.Select
                | QItemSelectionModel.SelectionFlag.Rows,
            )

    def _selection_changed(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._rows) and self.opened is not None:
            track, index = self._rows[row]
            self.cursor_sector = self._row_starts[row]
            self._show_position(track, index, self.cursor_sector)
        self.overview.select(self._selected_points())
        self._controls()

    def _show_position(self, track: int, index: int, sector: int) -> None:
        self.position.setText(
            f"Track: {track + 1:02d}    Index: {index:02d}    Time: {cd_time(sector)}"
        )

    def _graph_clicked(
        self, track: int, index: int, sector: int, modifiers: object
    ) -> None:
        if (track, index) not in self._rows:
            return
        row = self._rows.index((track, index))
        model = self.table.selectionModel()
        assert model is not None
        target = self.table.model().index(row, 0)
        assert isinstance(modifiers, Qt.KeyboardModifier)
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            model.setCurrentIndex(
                target,
                QItemSelectionModel.SelectionFlag.Toggle
                | QItemSelectionModel.SelectionFlag.Rows,
            )
        elif row not in self._selected_rows():
            # Pressing a selected row keeps the selection, so it can be dragged.
            self.table.selectRow(row)
        # Playback starts where the graph was clicked, not at the index.
        self.cursor_sector = max(0, sector)
        self._show_position(track, index, self.cursor_sector)

    def _overview_scrolled(self) -> None:
        view = self.overview
        self.overview_scroll.blockSignals(True)
        self.overview_scroll.setVisible(view.zoom > 1)
        self.overview_scroll.setRange(
            0, max(0, view.total_sectors - view.visible_sectors)
        )
        self.overview_scroll.setPageStep(view.visible_sectors)
        self.overview_scroll.setSingleStep(max(1, view.visible_sectors // 10))
        self.overview_scroll.setValue(view.view_start)
        self.overview_scroll.blockSignals(False)
        self.zoom_out.setEnabled(view.zoom > 1)

    def play_start_sector(self) -> int:
        return self.cursor_sector

    def show_play_position(self, sector: int | None) -> None:
        """Follow playback in the graph and the Track/Index/Time readouts."""
        self.overview.set_play_sector(sector)
        plan = self.overview.plan
        if sector is None or plan is None:
            return
        for row, track in enumerate(plan.tracks):
            if sector < track.end:
                self._show_position(row, track.index_at(sector), sector)
                return

    def current_project(self) -> OpenProject:
        """The layout with the CD information fields applied."""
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
        """Show a layout that was created or loaded; it has no unsaved edits."""
        assert isinstance(opened, OpenProject)
        self._show_layout(opened)
        self.modified = False

    def _edited(
        self,
        opened: OpenProject,
        *,
        select: set[tuple[int, int]] | None = None,
    ) -> None:
        """Show an edit of the current layout and select the edited rows."""
        self._show_layout(opened)
        self.modified = True
        if select:
            self._select_points(select)

    def _show_layout(self, opened: OpenProject) -> None:
        plan = plan_disc(opened.project)
        self.opened = opened
        self.title.setText(opened.project.title)
        self.performer.setText(opened.project.performer)
        self.composer.setText(opened.project.composer)
        self.catalog.setText(opened.project.catalog)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self._rows.clear()
        self._row_starts.clear()
        source_names = {
            source.name: source.audio.path.name for source in opened.sources
        }
        for index_row in index_rows(plan):
            track = plan.tracks[index_row.track]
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
            # EAC's Relative Position counts from the track's INDEX 01; pregap
            # positions are negative.
            values = (
                f"{track.number:02d}",
                track.metadata.title,
                f"{index_row.index:02d}",
                cd_time(index_row.start),
                cd_time(index_row.start - track.index_one),
                cd_time(index_row.end - index_row.start),
                source,
                " · ".join(flags),
            )
            table_row = self.table.rowCount()
            self.table.insertRow(table_row)
            self._rows.append(index_row.point)
            self._row_starts.append(index_row.start)
            for column, value in enumerate(values):
                self.table.setItem(table_row, column, QTableWidgetItem(value))
        self.table.blockSignals(False)
        self.sources.setRowCount(len(opened.sources))
        for row, source in enumerate(opened.sources):
            values = (
                str(row + 1),
                source.audio.path.name,
                cd_time((source.frames + 587) // 588),
                str(source.audio.path.parent),
            )
            # A file standing in for one the CUE names differently is shown in
            # italics, with the CUE's name in its tooltip.
            cue_name = opened.cue_names.get(source.audio.path)
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if cue_name is not None:
                    font = item.font()
                    font.setItalic(True)
                    item.setFont(font)
                    item.setToolTip(f"The CUE names this file {cue_name}")
                self.sources.setItem(row, column, item)
        self.overview.set_plan(plan)
        self.position.setText("Track: —    Index: —    Time: —")
        self.cursor_sector = 0
        self.length.setText(f"{len(plan.tracks)} tracks · {cd_time(plan.lead_out)}")
        notices = list(opened.notices)
        notices.extend(code_issues(opened.project))
        if any(track.padding_frames for track in plan.tracks):
            notices.append("Track endings will be padded to whole CD sectors.")
        self.status.setText("\n".join(notices))
        self.layout_changed.emit()
        self._controls()

    def _new(self) -> None:
        if self.busy:
            return
        if self.opened is not None and not self._confirm("New CUE Sheet", NEW_LAYOUT):
            return
        self._clear()

    def _clear(self) -> None:
        self.opened = None
        self.cue_path = None
        self.modified = False
        self.cursor_sector = 0
        self._rows.clear()
        self._row_starts.clear()
        self.overview.set_plan(None)
        self.sources.setRowCount(0)
        self.table.setRowCount(0)
        for field in (self.title, self.performer, self.composer, self.catalog):
            field.clear()
        self.length.setText("No tracks")
        self.status.clear()
        self.layout_changed.emit()
        self._controls()

    def _add_files(
        self, *, mode: Literal["tracks", "pregaps", "indices"] = "tracks"
    ) -> None:
        names, _ = QFileDialog.getOpenFileNames(
            self, "Add audio", "", "Audio (*.wav *.flac *.mp3 *.m4a *.opus)"
        )
        if not names or self._closing:
            return
        try:
            current = self.current_project() if self.opened else None
        except ValueError as error:
            self.status.setText(str(error))
            return
        paths = self._confirm_duplicates(tuple(Path(name) for name in names))
        if not paths:
            return

        add_gap = self.menu_actions["append_gap"].isChecked()
        copy_permitted = self.default_copy_permitted

        def load(cancel: CancellationToken) -> AppendedFiles:
            return append_readable_files(
                current,
                paths,
                cancel,
                mode=mode,
                add_gap=add_gap,
                copy_permitted=copy_permitted,
            )

        self.run("Opening audio…", load, self._appended)

    def _confirm_duplicates(self, paths: tuple[Path, ...]) -> tuple[Path, ...]:
        """Ask before adding a file that is already in the layout, as EAC does."""
        if self.opened is None:
            return paths
        used = {source.audio.path for source in self.opened.sources}
        kept = []
        for path in paths:
            if path.resolve() in used:
                question = (
                    f"The file {path}\n\nalready exists in your current layout! "
                    "Do you really want to add it?"
                )
                if not self._confirm("CD Layout Editor", question):
                    continue
            kept.append(path)
        return tuple(kept)

    def _appended(self, value: object) -> None:
        assert isinstance(value, AppendedFiles)
        if value.opened is not None:
            self._edited(value.opened)
        if value.rejected:
            self._show_rejected(value.rejected)

    def _show_rejected(self, rejected: tuple[RejectedFile, ...]) -> None:
        box = QMessageBox(
            QMessageBox.Icon.Warning,
            "File open error",
            NOT_ACCEPTED + "\n\n" + "\n".join(str(file.path) for file in rejected),
            QMessageBox.StandardButton.Ok,
            self,
        )
        box.setDetailedText(
            "\n".join(f"{file.path.name}: {file.reason}" for file in rejected)
        )
        box.open()

    def _open_project(self) -> None:
        if self.busy:
            return
        if self.opened is not None and not self._confirm("Load CUE Sheet", LOAD_LAYOUT):
            return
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
            opened = self.current_project()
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
                self._project_saved,
            )

    def _project_saved(self, _: object) -> None:
        self.modified = False
        self.status.setText("Project saved")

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
            opened = self.current_project()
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
            self.modified = False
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
            opened = self.current_project()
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
                        assert isinstance(result, OpenProject)
                        self._edited(result)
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

    def _index_edit(self) -> None:
        """EAC's Index Edit, for every selected row."""
        if self.busy or self.opened is None:
            return
        points = self._selected_points()
        if not points:
            return

        try:
            current = self.current_project()
            rows = index_rows(plan_disc(current.project))
            selected = [row for row in rows if row.point in points]
            dialog = IndexEditDialog(current.project, rows, selected, self)
            if dialog.exec() != QDialog.DialogCode.Accepted or self._closing:
                return
            if dialog.result_project == current.project:
                return
            edited = replace(current, project=dialog.result_project)
            self._edited(edited, select=points)
        except ValueError as error:
            self.status.setText(str(error))

    def _properties(self) -> None:
        """OAC's Track properties: titles, gaps and indices of one track."""
        if self.busy or self.opened is None:
            return
        tracks = self._selected_tracks()
        if len(tracks) != 1:
            return

        (row,) = tracks
        try:
            current = self.current_project()
            dialog = TrackDialog(current.project.tracks[row], self, first=row == 0)
            if dialog.exec() != QDialog.DialogCode.Accepted or self._closing:
                return
            tracks_list = list(current.project.tracks)
            tracks_list[row] = dialog.result_track
            project = replace(current.project, tracks=tuple(tracks_list))
            self._edited(replace(current, project=project), select={(row, 1)})
        except ValueError as error:
            self.status.setText(str(error))

    def _remove(self) -> None:
        points = self._selected_points()
        if self.busy or self.opened is None or not points:
            return

        try:
            current = self.current_project()
            project = remove_points(current.project, points)
            if project is None:
                self._clear()
                return
            first = min(track for track, _index in points)
            remaining = min(first, len(project.tracks) - 1)
            self._edited(replace(current, project=project), select={(remaining, 1)})
        except ValueError as error:
            self.status.setText(str(error))

    def _move(self, distance: int) -> None:
        tracks = self._selected_tracks()
        if self.busy or self.opened is None or not tracks:
            return
        try:
            current = self.current_project()
            project, moved = move_tracks(current.project, tracks, distance)
            if project is current.project:
                return
            self._edited(
                replace(current, project=project),
                select={(track, 1) for track in moved},
            )
        except ValueError as error:
            self.status.setText(str(error))

    def _move_track(self, row: int, before: int) -> None:
        """Move one track dragged in the graph."""
        self._place({row}, before)

    def _rows_dropped(self, table_row: int) -> None:
        """Move the selected tracks to where list rows were dropped."""
        tracks = self._selected_tracks()
        if not tracks or self.opened is None:
            return
        if table_row >= len(self._rows):
            before = len(self.opened.project.tracks)
        else:
            track = self._rows[table_row][0]
            first_row = next(
                row for row, (owner, _index) in enumerate(self._rows) if owner == track
            )
            # A drop inside a track's rows places the tracks after it.
            before = track if table_row == first_row else track + 1
        self._place(tracks, before)

    def _place(self, tracks: set[int], before: int) -> None:
        if self.busy or self.opened is None:
            return
        try:
            current = self.current_project()
            project, moved = place_tracks(current.project, tracks, before)
            if project.tracks == current.project.tracks:
                return
            self._edited(
                replace(current, project=project),
                select={(track, 1) for track in moved},
            )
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
        self.write_options.offsets = corrections
        self.completion = corrections.completion
        self.cdtext.setChecked(corrections.cd_text)
        self.codes.setChecked(corrections.codes)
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
        self._controls()

    def start_write(self) -> None:
        if self.busy or self._closing or self.media is None:
            return
        try:
            opened = self.current_project()
            options = WriteOptions(
                speed_kbps=self.speed.currentData(),
                simulate=self.write_options.test_write(),
                verify=self.verify.isChecked(),
                write_offset=self.write_options.offsets.write,
                cd_text=self.cdtext.isChecked(),
                codes=self.codes.isChecked(),
                overread=self.write_options.offsets.overread,
                uppercase=self.uppercase,
                include_artist=self.include_artist,
                completion=self.completion,
                leave_open=self.write_options.leave_open(),
                first_track=self.write_options.chosen_first_track(),
            )
            if options.codes:
                validate_codes(opened.project)
            plan = plan_disc(
                opened.project, self.media.next_session(options.first_track)
            )
            check_cd_text_size(plan, options)
        except ValueError as error:
            self.status.setText(str(error))
            self.write_options.error.setText(str(error))
            return
        disc_type, problem = saved_disc_type(self.disc_types, self.media)
        if problem:
            self.status.setText(problem)
        answers = ask_write_limits(self.write_options, plan, self.media, disc_type)
        if answers is None:
            return
        options = replace(
            options, short_tracks=answers.short_tracks, overburn=answers.overburn
        )
        self.write_options.accept()
        self.last_result = None
        self.write_progress.begin(simulated=options.simulate, plan=plan, compact=False)
        media = self.media
        correction = self.write_options.offsets.read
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
        self._erase_disc(quick=False)

    def _quick_erase(self) -> None:
        self._erase_disc(quick=True)

    def _erase_disc(self, *, quick: bool) -> None:
        if self.media is None or self.busy:
            return
        title = "Quick Erase CD-RW" if quick else "Full Erase CD-RW"
        if not self._confirm(title, ERASE_DISC):
            return
        media = self.media
        # EAC's small CD Write window, then its own result message.
        self.write_progress.begin("Erasing CD-RW", compact=True)
        self._erasing = True
        self.run(
            "Erasing…",
            lambda token: self.service.erase(
                media, token, self.progress_changed.emit, quick=quick
            ),
            self._erased,
        )

    def _erase_result(self, success: bool, error: str) -> None:
        prompt = self.write_progress.result_prompt
        prompt.setWindowTitle("Erasing CD-RW")
        prompt.setIcon(
            QMessageBox.Icon.Information if success else QMessageBox.Icon.Warning
        )
        prompt.setText(ERASED if success else NOT_ERASED)
        prompt.setInformativeText("" if success else error)
        prompt.setDetailedText("")
        prompt.open()

    def _erased(self, _: object) -> None:
        self.media = None
        self.status.setText("CD-RW erased. Refresh to inspect it.")
        self.progress.setRange(0, 1000)
        self.progress.setValue(1000)
