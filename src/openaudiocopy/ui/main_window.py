"""The EAC-style main window, composed from independent Qt components."""

from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QMainWindow,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.availability import FeatureMenu
from openaudiocopy.ui.controller import WindowController
from openaudiocopy.ui.icons import icon
from openaudiocopy.ui.menus import MenuBar
from openaudiocopy.ui.models.tracks import TrackModel
from openaudiocopy.ui.task_runner import TaskDialog
from openaudiocopy.ui.widgets.cover import CoverPanel
from openaudiocopy.ui.widgets.drive import DrivePanel
from openaudiocopy.ui.widgets.metadata import MetadataForm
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

        self.setWindowTitle("OpenAudioCopy")
        self.resize(1269, 616)
        self.setMinimumSize(1050, 580)

        self.active_dialog: QDialog | None = None
        self._close_pending = False
        self._close_retry = QTimer(self)
        self._close_retry.setSingleShot(True)
        self._close_retry.timeout.connect(self.close)

        self.menus = MenuBar(self)
        self.quit_action = self.menus.actions["quit"]

        self.model = TrackModel()
        self.table = TrackView(self.model)
        self.metadata = MetadataForm()
        self.drive = DrivePanel()
        self.cover = CoverPanel()
        self.profiles = ProfileBar()

        self.check_all = QCheckBox("Select/Deselect all")
        self.check_all.setObjectName("selectAllTracks")
        self.check_all.setTristate(True)

        self.position = PlaybackSlider()

        self.extraction_buttons: dict[str, QToolButton] = {}
        self._build_layout()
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
        self.check_all.clicked.connect(self.controller.check_all)
        self.model.checked_changed.connect(self.controller.selection_changed)

        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._track_menu)

        if demo:
            self.controller.load_demo()
        else:
            self.controller.clear_disc()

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

    def show_dialog(self, dialog: QDialog) -> None:
        self.active_dialog = dialog
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(self._dialog_finished)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.show()

    def _dialog_finished(self) -> None:
        self.active_dialog = None

    @property
    def closing(self) -> bool:
        return self._close_pending

    def closeEvent(self, event: QCloseEvent) -> None:
        self._close_pending = True
        if not self.controller.playback.service.shutdown():
            self._close_retry.start(50)
            event.ignore()
            return
        if isinstance(self.active_dialog, TaskDialog) and self.active_dialog.busy:
            self.active_dialog.reject()
            self._close_retry.start(50)
            event.ignore()
            return

        if self.controller.engine.busy:
            self.controller.engine.encoders.suspend()
            self.controller.engine.cancel()
            self._close_retry.start(100)
            event.ignore()
            return

        self.controller.close_encoders()
        self._close_retry.stop()

        if self.active_dialog is not None:
            self.active_dialog.close()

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

        menu = FeatureMenu(self)
        menu.setToolTipsVisible(True)

        for name in (
            "copy_wav",
            "copy_compressed",
            "test_copy_wav",
            "test_tracks",
            "rename",
        ):
            menu.addAction(self.menus.actions[name])

        menu.addSeparator()
        menu.addAction(self.menus.actions["select_all"])
        menu.addAction(self.menus.actions["invert_selection"])

        menu.exec(self.table.viewport().mapToGlobal(position))
