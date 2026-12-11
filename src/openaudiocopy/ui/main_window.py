"""The EAC-style main window, composed from independent Qt components."""

from contextlib import suppress
from pathlib import Path

from PySide6.QtCore import QByteArray, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QMainWindow,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy import release
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.availability import FeatureMenu
from openaudiocopy.ui.beginner import beginner_menus
from openaudiocopy.ui.controller import WindowController
from openaudiocopy.ui.help_pages import HelpKey
from openaudiocopy.ui.icons import icon
from openaudiocopy.ui.menus import MenuBar
from openaudiocopy.ui.models.tracks import Column, TrackModel
from openaudiocopy.ui.widgets.cover import CoverPanel
from openaudiocopy.ui.widgets.drive import DrivePanel
from openaudiocopy.ui.widgets.hidden_audio import HiddenAudioNotice
from openaudiocopy.ui.widgets.metadata import MetadataForm
from openaudiocopy.ui.widgets.name_completion import ReturnNavigation
from openaudiocopy.ui.widgets.playback import PlaybackSlider
from openaudiocopy.ui.widgets.profiles import ProfileBar
from openaudiocopy.ui.widgets.track_view import TrackView


class MainWindow(QMainWindow):
    def __init__(
        self,
        *,
        demo: bool = False,
        settings: Preferences | None = None,
        library_path: Path | None = None,
    ) -> None:
        super().__init__()

        self.setWindowTitle(release.title())
        self.resize(1269, 616)
        self.setMinimumSize(1050, 580)

        self.active_dialog: QDialog | None = None
        self.document_windows: list[QDialog] = []
        # Closing because of a process signal; see close_for_signal.
        self.terminating = False
        self._dialog_media_id: str | None = None
        self._previous_dialogs: dict[QDialog, tuple[QDialog | None, str | None]] = {}
        self._close_pending = False
        self._close_retry = QTimer(self)
        self._close_retry.setSingleShot(True)
        self._close_retry.timeout.connect(self.close)

        self.menus = MenuBar(self)
        beginner_menus().bind(self, self.menus.set_beginner)
        # F1 in any window opens its page on the website; the menu's own
        # shortcut only reaches the main window.
        help_key = HelpKey(lambda: self.menus.actions["help"].shortcuts(), self)
        application = QApplication.instance()
        if application is not None:
            application.installEventFilter(help_key)
        self.quit_action = self.menus.actions["quit"]

        self.model = TrackModel()
        self.table = TrackView(self.model)
        self.metadata = MetadataForm()
        self.drive = DrivePanel()
        self.cover = CoverPanel()
        self.profiles = ProfileBar()
        self.hidden_audio = HiddenAudioNotice()

        self.check_all = QCheckBox("Select/Deselect all")
        self.check_all.setObjectName("selectAllTracks")
        self.check_all.setTristate(True)

        self.position = PlaybackSlider()

        self.extraction_buttons: dict[str, QToolButton] = {}
        self._build_layout()
        self._header_order()
        self.setMinimumHeight(max(580, self.minimumSizeHint().height()))

        self.controller = WindowController(
            self, settings=settings, library_path=library_path
        )
        self.controller.engine.completed.connect(self._engine_stopped)

        for name, action in self.menus.actions.items():
            action.triggered.connect(
                lambda _checked=False, command=name: self.controller.execute(command)
            )

        self.drive.command_requested.connect(self.controller.transport)
        self.profiles.command_requested.connect(self.controller.execute)
        self.metadata.edited.connect(self.controller.metadata_edited)
        self.cover.numbering_changed.connect(self.controller.numbering_edited)
        self.cover.continue_number.clicked.connect(
            self.controller.continue_track_numbering
        )
        self.check_all.clicked.connect(self.controller.check_all)
        self.model.checked_changed.connect(self.controller.selection_changed)

        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._track_menu)

        self._restore_window_state()

        if demo:
            self.controller.load_demo()
        else:
            self.controller.clear_disc()

    def _header_order(self) -> None:
        """Return and Tab go through the album fields in EAC's order, then on
        to the disc numbers and the track list."""
        fields = [
            *self.metadata.fields.values(),
            self.cover.first_track,
            self.cover.disc_count,
            self.cover.disc_number,
        ]
        for before, after in zip(fields, fields[1:], strict=False):
            QWidget.setTabOrder(before, after)
        self.header_navigation = ReturnNavigation(fields, self._enter_track_list, self)

    def _enter_track_list(self) -> None:
        if self.model.rowCount():
            self.table.setCurrentIndex(self.model.index(0, Column.TITLE))
        self.table.setFocus(Qt.FocusReason.TabFocusReason)

    def _restore_window_state(self) -> None:
        """Bring back the size, place and columns of the last session."""
        settings = self.controller.settings
        geometry = str(settings.get("window/main/geometry"))
        if geometry:
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
        columns = str(settings.get("window/main/columns"))
        header = self.table.horizontalHeader()
        # A saved state from a list with other columns is not restored.
        if columns and header.count() == self.model.columnCount():
            header.restoreState(QByteArray.fromBase64(columns.encode("ascii")))

    def _save_window_state(self) -> None:
        geometry = bytes(self.saveGeometry().toBase64().data()).decode("ascii")
        header = self.table.horizontalHeader().saveState()
        columns = bytes(header.toBase64().data()).decode("ascii")
        # When this cannot be saved the window still closes, and opens at its
        # default size next time.
        with suppress(OSError, ValueError):
            self.controller.settings.update(
                {"window/main/geometry": geometry, "window/main/columns": columns}
            )

    def _build_layout(self) -> None:
        center = QWidget()
        layout = QVBoxLayout(center)
        layout.setContentsMargins(5, 10, 5, 0)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(18)
        header.addWidget(self.drive)
        header.addWidget(self.metadata, 1)
        layout.addLayout(header)

        content = QHBoxLayout()
        content.setSpacing(3)
        content.setContentsMargins(0, 0, 16, 0)

        sidebar = QVBoxLayout()
        sidebar.setContentsMargins(0, 27, 3, 0)
        sidebar.setSpacing(10)

        for command, graphic, tooltip in (
            ("copy_wav", "wav", "Copy selected tracks uncompressed (F5)"),
            (
                "copy_compressed",
                "compressed",
                "Copy selected tracks compressed (Shift+F5)",
            ),
            ("image_wav", "image", "Copy image and create CUE sheet (Alt+F7)"),
            ("write_disc", "write", "Write CD-R / Layout editor (Alt+W)"),
        ):
            button = QToolButton()
            button.setObjectName(command)
            button.setAccessibleName(tooltip)
            button.setToolTip(tooltip)
            button.setIcon(icon(graphic))
            button.setIconSize(QSize(62, 62))
            button.setFixedSize(70, 66)

            button.clicked.connect(
                lambda _checked=False, name=command: self.controller.execute(name)
            )

            self.extraction_buttons[command] = button
            sidebar.addWidget(button)

        sidebar.addStretch()
        content.addLayout(sidebar)

        tracks = QVBoxLayout()
        tracks.setSpacing(3)
        tracks.addWidget(self.check_all)
        tracks.addWidget(self.hidden_audio)
        tracks.addWidget(self.table, 1)
        tracks.addWidget(self.position)
        content.addLayout(tracks, 1)

        self.cover_toggle = QToolButton()
        self.cover_toggle.setText("›\n›\n›")
        self.cover_toggle.setAccessibleName("Hide CD cover panel")
        self.cover_toggle.setFixedWidth(18)
        self.cover_toggle.clicked.connect(self._toggle_cover)

        content.addWidget(self.cover_toggle)
        content.addWidget(self.cover)
        layout.addLayout(content, 1)
        layout.addWidget(self.profiles)

        self.setCentralWidget(center)

    def show_dialog(
        self, dialog: QDialog, *, media_id: str | None = None, visible: bool = True
    ) -> None:
        if dialog is not self.active_dialog:
            self._previous_dialogs[dialog] = (self.active_dialog, self._dialog_media_id)
        self.active_dialog = dialog
        self._dialog_media_id = media_id
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(lambda: self._dialog_finished(dialog))
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        if visible:
            dialog.show()

    def show_document_window(self, window: QDialog) -> None:
        self.document_windows.append(window)
        window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        window.setWindowModality(Qt.WindowModality.NonModal)
        window.finished.connect(lambda: self._document_closed(window))
        window.show()

    def _document_closed(self, window: QDialog) -> None:
        # Closing the application can finish a window twice: once when its
        # work ends and again when the window itself closes.
        if window in self.document_windows:
            self.document_windows.remove(window)

    def _dialog_finished(self, dialog: QDialog) -> None:
        previous, media_id = self._previous_dialogs.pop(dialog, (None, None))
        if self.active_dialog is dialog:
            try:
                visible = previous is not None and previous.isVisible()
            except RuntimeError:
                visible = False
            self.active_dialog = previous if visible else None
            self._dialog_media_id = media_id if visible else None

    def show_cleanup_problem(self, dialog: QDialog) -> None:
        if self.active_dialog is dialog or dialog in self.document_windows:
            self._close_pending = False
            self._close_retry.stop()
            self.show()
            dialog.show()

    def disc_removed(self, media_id: str) -> None:
        if self.active_dialog is not None and self._dialog_media_id == media_id:
            self.active_dialog.reject()

    @property
    def closing(self) -> bool:
        return self._close_pending

    def close_for_signal(self) -> None:
        """Close for SIGINT or SIGTERM: a running extraction stops without
        asking, since nobody may be there to answer."""
        self.terminating = True
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._close_pending = True
        if self.active_dialog is not None:
            self.active_dialog.reject()
            if not self._close_pending:
                # Cancelling an unsaved-work prompt must leave services usable.
                event.ignore()
                return
            if self.active_dialog is not None:
                # Closing a child can restore another dialog with its own work
                # and cleanup. Unwind one at a time before shutting services down.
                self._close_retry.start(50)
                event.ignore()
                return

        for window in tuple(self.document_windows):
            window.reject()
            if not self._close_pending:
                event.ignore()
                return
            if window in self.document_windows:
                self._close_retry.start(50)
                event.ignore()
                return

        if not self.controller.insertion.shutdown():
            self._close_retry.start(50)
            event.ignore()
            return
        if not self.controller.media.shutdown():
            self._close_retry.start(50)
            event.ignore()
            return
        if not self.controller.playback.service.shutdown():
            self._close_retry.start(50)
            event.ignore()
            return
        if not self.controller.workspaces.shutdown():
            self._close_retry.start(100)
            event.ignore()
            return

        self.controller.playback.save_volume()
        # The loaded CD's last changes reach its library entry.
        self.controller.library_sync.shutdown()
        self._save_window_state()
        self._close_retry.stop()

        super().closeEvent(event)

    def _engine_stopped(self) -> None:
        if self._close_pending:
            # Allow the progress view to consume the same completion signal before
            # closing its parent and scheduling deletion of the modal dialog.
            self._close_retry.start(0)

    def _toggle_cover(self) -> None:
        visible = not self.cover.isVisible()
        self.cover.setVisible(visible)
        self.cover_toggle.setText("›\n›\n›" if visible else "‹\n‹\n‹")
        self.cover_toggle.setAccessibleName(
            "Hide CD cover panel" if visible else "Show CD cover panel"
        )

    def _track_menu(self, position: QPoint) -> None:
        if not self.model.tracks:
            return
        menu = self.track_menu()
        menu.exec(self.table.viewport().mapToGlobal(position))
        menu.deleteLater()

    def track_menu(self) -> FeatureMenu:
        """EAC's track-list popup, built from the main menu's own actions."""
        actions = self.menus.actions
        menu = FeatureMenu(self)
        menu.setToolTipsVisible(True)

        def submenu(parent: QMenu, title: str, names: tuple[str | None, ...]) -> QMenu:
            child = FeatureMenu(title, parent)
            child.setToolTipsVisible(True)
            for name in names:
                if name is None:
                    child.addSeparator()
                else:
                    child.addAction(actions[name])
            parent.addMenu(child)
            return child

        submenu(menu, "&Copy Selected Tracks", ("copy_wav", "copy_compressed"))
        # EAC's popup says "Copy & Test" where its Action menu says "Test & Copy".
        submenu(
            menu,
            "C&opy && Test Selected Tracks",
            ("test_copy_wav", "test_copy_compressed"),
        )
        menu.addAction(actions["test_tracks"])
        menu.addSeparator()

        edit = submenu(
            menu,
            "Edit",
            ("select_all", "invert_selection", None, "rename", None, "shuffle"),
        )
        submenu(edit, "&Sort", ("sort_number", "sort_title", "sort_length"))

        player = FeatureMenu("CD Player Functions", menu)
        for name, label in (
            ("play", "Play"),
            ("pause", "Pause"),
            ("stop", "Stop"),
            ("next", "Next Title"),
            ("previous", "Previous Title"),
        ):
            # The toolbar buttons keep Pause's pressed state in step.
            button = self.drive.buttons[name]
            action = player.addAction(label)
            action.setEnabled(button.isEnabled())
            action.triggered.connect(button.click)
        menu.addMenu(player)

        submenu(
            menu,
            "Options",
            (
                "settings_drive",
                "settings_eac",
                "settings_compression",
                "settings_database",
                "settings_editor",
            ),
        )
        return menu
