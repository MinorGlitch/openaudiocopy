"""Choose an editor output, then perform encoding and replacement off the UI thread."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QFileDialog, QMessageBox

from openaudiocopy.application.editor.files import (
    SavedAudio,
    export_warnings,
    save_audio,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.outputs.replacement import file_sha256

if TYPE_CHECKING:
    from .window import EditorWindow


def save_editor(
    dialog: EditorWindow, *, save_as: bool = False, selection: bool = False
) -> None:
    if not dialog.editable():
        return
    doc = dialog.document
    assert doc is not None
    audio = doc.snapshot
    if selection:
        region = dialog.selected_region(whole_if_empty=False)
        audio = audio.slice(region.start, region.frames)
    if not audio.frames:
        dialog.status.setText("Select some audio to export.")
        return
    destination = doc.path
    if (
        save_as
        or selection
        or destination is None
        or destination.suffix.lower() not in (".wav", ".wave", ".flac", ".m4a")
    ):
        default = str(destination.with_suffix(".flac")) if destination else "audio.flac"
        if destination is None and doc.protected_source is not None:
            original = doc.protected_source
            suffix = " - edited" if dialog.source_copy else " - CD quality"
            default = str(original.with_name(original.stem + suffix + ".flac"))
        if selection:
            default = str(Path(default).with_stem(Path(default).stem + " selection"))
        filename, selected_filter = QFileDialog.getSaveFileName(
            dialog,
            "Export Selection" if selection else "Save Audio",
            default,
            "FLAC audio (*.flac);;ALAC audio (*.m4a);;WAV audio (*.wav)",
        )
        if not filename:
            return
        destination = Path(filename)
        if not destination.suffix:
            destination = destination.with_suffix(
                {"WAV": ".wav", "ALAC": ".m4a"}.get(selected_filter.split()[0], ".flac")
            )
    destination = destination.absolute()
    try:
        doc.check_save_path(destination)
        warnings = doc.metadata.warnings + export_warnings(
            doc.metadata.tags, destination
        )
    except ValueError as error:
        dialog.status.setText(str(error))
        return
    if (
        warnings
        and QMessageBox.warning(
            dialog,
            "Output Metadata",
            "\n".join(warnings),
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        != QMessageBox.StandardButton.Save
    ):
        return

    replacing_source = destination == doc.path
    existed = destination.exists() or destination.is_symlink()
    stat = destination.stat(follow_symlinks=False) if existed else None

    def save(cancel: CancellationToken) -> SavedAudio:
        doc.check_save_path(destination)
        expected = doc.source_sha256 if replacing_source else None
        if existed and not replacing_source:
            if (
                destination.is_symlink()
                or destination.stat(follow_symlinks=False) != stat
            ):
                raise ValueError("The destination changed after you selected it")
            expected = file_sha256(destination, cancel)
            if destination.stat(follow_symlinks=False) != stat:
                raise ValueError("The destination changed while it was being checked")
        return save_audio(
            audio,
            doc.metadata.tags,
            destination,
            expected,
            cancel,
            dialog.worker_progress.report,
        )

    dialog._operation = "save"
    dialog._save_audio = audio
    dialog._save_selection = selection
    dialog.start_operation(save)
    dialog.status.setText("Saving audio…")
    dialog.progress.setRange(0, 0)
    dialog.refresh()
