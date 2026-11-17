"""Standalone metadata editing for saved files, independent of the inserted CD."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QFileDialog

from openaudiocopy.core.models.formats import audio_filter
from openaudiocopy.ui.tagging.window import TagFilesDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


def show_tag_editor(controller: WindowController) -> None:
    window = controller.window
    if window.closing:
        return
    paths, _ = QFileDialog.getOpenFileNames(
        window, "Choose files to tag or rename", "", audio_filter(tagged=True)
    )
    if paths and not window.closing:
        window.show_document_window(
            TagFilesDialog(tuple(Path(p) for p in paths), controller.settings, window)
        )
