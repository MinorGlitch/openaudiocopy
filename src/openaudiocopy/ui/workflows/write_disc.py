"""Compose native or isolated virtual recording behind the same writing window."""

from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

from openaudiocopy.application.writing.project import OpenProject, open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.catalog import ARTIST
from openaudiocopy.demo.writing import VirtualWriter, album_files
from openaudiocopy.devices.writing.disc_types import DiscTypeStore
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.writing.job import RecorderJobWindow
from openaudiocopy.ui.writing.transport import bind_layout_playback
from openaudiocopy.ui.writing.virtual import VirtualDiscDialog
from openaudiocopy.ui.writing.window import WritingWindow

from .recorders import recording_context

if TYPE_CHECKING:
    from openaudiocopy.demo.workspace import DemoWorkspace
    from openaudiocopy.ui.controller import WindowController


def _virtual_controls(
    window: WritingWindow, workspace: DemoWorkspace, backend: VirtualWriter
) -> None:
    dialog = VirtualDiscDialog(window, album=True)
    window.virtual_disc_button.show()
    window.virtual_disc_button.clicked.connect(dialog.open)

    def load(token: CancellationToken) -> OpenProject:
        paths = album_files(workspace.album, backend.root / "album", token)
        opened = open_files(paths, token)
        return replace(
            opened,
            project=replace(
                opened.project, title=workspace.album.title, performer=ARTIST
            ),
        )

    def inserted(_: object) -> None:
        QTimer.singleShot(0, window, window.inspect)

    def new_disc(selected: str) -> None:
        window.run(
            "Inserting virtual disc…",
            lambda token: backend.insert(selected, token),
            inserted,
        )

    dialog.album_requested.connect(
        lambda: window.run("Preparing virtual album…", load, window.set_project)
    )
    dialog.insert_requested.connect(new_disc)
    dialog.close_tray_requested.connect(
        lambda: window.run(
            "Closing virtual tray…",
            lambda token: backend.close_tray(backend.recorder.identifier, token),
            inserted,
        )
    )


def _apply_layout_options(window: WritingWindow, controller: WindowController) -> None:
    settings = controller.settings
    window.default_copy_permitted = bool(settings.get("write/disable_copy_flag"))
    window.uppercase = bool(settings.get("write/uppercase"))
    window.include_artist = bool(settings.get("write/include_artist"))


def _remember_append_gap(window: WritingWindow, controller: WindowController) -> None:
    """Layout → Add 2 Second Gap On Append keeps its state between sessions."""
    action = window.menu_actions["append_gap"]
    action.setChecked(bool(controller.settings.get("write/append_gap")))
    action.toggled.connect(
        lambda checked: controller.settings.update({"write/append_gap": checked})
    )


def _show_layout_options(window: WritingWindow, controller: WindowController) -> None:
    """EAC's Options... button: the Write page, which holds the editor's options."""
    if window.busy:
        return
    controller.execute("settings_eac")
    dialog = controller.window.active_dialog
    if not isinstance(dialog, SettingsDialog):
        return
    dialog.show_page("Write")
    dialog.accepted.connect(lambda: _apply_layout_options(window, controller))


def show_writing(controller: WindowController) -> None:
    if controller.window.closing:
        return
    for existing in controller.window.document_windows:
        if isinstance(existing, WritingWindow):
            existing.raise_()
            existing.activateWindow()
            return
    workspace = controller.virtual_workspace
    context = recording_context(controller)
    window = WritingWindow(context.service, controller.window)
    window.beep = bool(controller.settings.get("general/beep"))
    window.corrections = context.corrections
    selector = controller.window.drive.selector
    window.recorder_labels = {
        selector.itemData(i): selector.itemText(i)
        for i in range(selector.count())
        if isinstance(selector.itemData(i), str)
    }
    _apply_layout_options(window, controller)
    # Beside the drive offsets: the virtual workspace keeps its own list.
    window.disc_types = DiscTypeStore(
        controller.drive_offsets.directory.parent / "cdr-types.json"
    )
    _remember_append_gap(window, controller)
    window.options_requested.connect(lambda: _show_layout_options(window, controller))
    bind_layout_playback(
        window,
        controller.playback.service,
        lambda: controller.playback.controls_available,
    )
    if workspace is not None:
        _virtual_controls(window, workspace, workspace.writer)
    # The general values until a recorder's disc is checked; that recorder's
    # own CD-Text, UPC/ISRC and overread choices then apply.
    snapshot = controller.settings.snapshot
    window.overread.setChecked(bool(snapshot.get("drive/offset/overread")))
    window.cdtext.setChecked(bool(snapshot.get("drive/writer/write_cd_text")))
    window.codes.setChecked(bool(snapshot.get("drive/writer/write_codes")))
    controller.window.show_document_window(window)
    QTimer.singleShot(0, window, window.discover)


def virtual_media_controls(window: RecorderJobWindow, backend: VirtualWriter) -> None:
    dialog = VirtualDiscDialog(window)
    window.virtual_disc_button.show()
    window.virtual_disc_button.clicked.connect(dialog.open)

    def inspected(_: object) -> None:
        QTimer.singleShot(0, window, window.inspect)

    def new_disc(selected: str) -> None:
        window.run(
            "Inserting virtual disc…",
            lambda token: backend.insert(selected, token),
            inspected,
        )

    dialog.insert_requested.connect(new_disc)
    dialog.close_tray_requested.connect(
        lambda: window.run(
            "Closing virtual tray…",
            lambda token: backend.close_tray(backend.recorder.identifier, token),
            inspected,
        )
    )
