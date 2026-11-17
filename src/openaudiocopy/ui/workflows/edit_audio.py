"""Tools → Process WAV entry point, using the shared file editor."""

from pathlib import Path
from typing import TYPE_CHECKING

from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.storage import preference_directory

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


def show_editor(controller: WindowController, *, path: Path | None = None) -> None:
    window = controller.window
    if window.closing or window.active_dialog is not None:
        return
    for editor in window.document_windows:
        if isinstance(editor, EditorWindow) and path is None:
            if editor.isMinimized():
                editor.showNormal()
            editor.raise_()
            editor.activateWindow()
            return

    working = preference_directory(controller.settings, "editor/general/temporary_path")
    dialog = EditorWindow(
        path,
        parent=window,
        working_directory=working,
        follow_playback=bool(controller.settings.get("editor/general/follow_playback")),
    )
    playback = controller.playback.service
    dialog.playback.set_volume(playback.volume)
    dialog.playback.set_device(playback.device_id)
    dialog.playback.set_gain_mode(playback.gain_mode)
    dialog.playback.gain_mode_changed.connect(playback.set_gain_mode)
    playback.gain_mode_changed.connect(dialog.playback.set_gain_mode)
    dialog.playback.volume_changed.connect(playback.set_volume)
    playback.volume_changed.connect(dialog.playback.set_volume)
    playback.device_changed.connect(dialog.playback.set_device)
    window.show_document_window(dialog)
