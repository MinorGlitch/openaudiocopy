"""Editor commands share the dialog's state and ordinary Qt menus."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QMenu, QMenuBar

if TYPE_CHECKING:
    from .window import EditorWindow


def editor_menus(dialog: EditorWindow) -> QMenuBar:
    bar = QMenuBar(dialog)
    file_menu = bar.addMenu("File")
    edit_menu = bar.addMenu("Edit")
    file_process_menu = bar.addMenu("Process File")
    process_menu = bar.addMenu("Process Selection")
    analysis_menu = bar.addMenu("Analyze")
    assert (
        file_menu and edit_menu and file_process_menu and process_menu and analysis_menu
    )

    def action(
        menu: QMenu,
        name: str,
        callback: Callable[[], None],
        shortcut: str = "",
        *,
        edit: bool = False,
    ) -> QAction:
        item = menu.addAction(name)
        assert item is not None
        item.triggered.connect(lambda _checked=False: callback())
        if shortcut:
            item.setShortcut(QKeySequence(shortcut))
        if edit:
            dialog.edit_actions.append(item)
        return item

    action(file_menu, "Open…", dialog.open_file, "Ctrl+O")
    action(file_menu, "Open example audio", dialog.load_example)
    action(file_menu, "Save", dialog.save_file, "Ctrl+S", edit=True)
    action(
        file_menu,
        "Save as…",
        lambda: dialog.save_file(save_as=True),
        "Ctrl+Shift+S",
        edit=True,
    )
    action(
        file_menu,
        "Export selection…",
        lambda: dialog.save_file(selection=True),
        edit=True,
    )
    action(file_menu, "Export spectrogram…", dialog.export_spectrogram)
    action(file_menu, "Copy view to clipboard", dialog.copy_view, "Ctrl+Shift+C")
    file_menu.addSeparator()
    action(file_menu, "Load Noise Profile…", dialog.noise_tools.load_profile)
    dialog.noise_save_action = action(
        file_menu, "Save Noise Profile…", dialog.noise_tools.save_profile
    )
    file_menu.addSeparator()
    action(file_menu, "Close", dialog.reject, "Ctrl+W")
    dialog.undo_action = action(edit_menu, "Undo", dialog.commands.undo, "Ctrl+Z")
    dialog.redo_action = action(edit_menu, "Redo", dialog.commands.redo, "Ctrl+Shift+Z")
    action(
        edit_menu, "Cut", lambda: dialog.commands.copy(cut=True), "Ctrl+X", edit=True
    )
    action(edit_menu, "Copy", dialog.commands.copy, "Ctrl+C")
    dialog.paste_action = action(
        edit_menu, "Paste", dialog.commands.paste, "Ctrl+V", edit=True
    )
    dialog.clipboard_actions.extend(
        (
            action(edit_menu, "Paste Mix…", dialog.clipboard_tools.mix, edit=True),
            action(
                edit_menu,
                "Find & Replace…",
                dialog.clipboard_tools.find_replace,
                edit=True,
            ),
        )
    )
    action(edit_menu, "Delete", dialog.commands.delete, "Backspace", edit=True)
    action(edit_menu, "Select all", dialog.select_all, "Ctrl+A")
    action(edit_menu, "Select Peak Range", dialog.commands.find_peak)
    action(edit_menu, "Play Peak Range", lambda: dialog.commands.find_peak(play=True))
    action(edit_menu, "Insert silence…", dialog.commands.insert_silence, edit=True)
    for label, name in (
        ("Normalize…", "Normalize"),
        ("Correct DC Offset…", "Remove DC offset"),
    ):
        action(
            file_process_menu,
            label,
            lambda name=name: dialog.commands.effect(name, whole_file=True),
            edit=True,
        )

    action(
        process_menu,
        "Remove Glitches…",
        lambda: dialog.commands.effect("Repair glitches"),
        edit=True,
    )
    action(process_menu, "Detect Pops…", dialog.commands.find_pops)
    action(
        process_menu,
        "Interpolate Selection",
        lambda: dialog.commands.effect("Interpolate"),
        edit=True,
    )
    action(
        process_menu,
        "Replace Frequencies",
        lambda: dialog.commands.effect("Replace Frequencies"),
        edit=True,
    )
    action(
        process_menu,
        "Smooth Selection",
        lambda: dialog.commands.effect("Smooth"),
        edit=True,
    )
    process_menu.addSeparator()
    action(
        process_menu, "Get Noise Profile from Selection", dialog.commands.capture_noise
    )
    action(
        process_menu,
        "Reduce Noise…",
        lambda: dialog.commands.effect("Noise reduction"),
        edit=True,
    )
    dialog.noise_preview_actions.extend(
        (
            action(
                process_menu,
                "Listen to Removed Noise",
                dialog.noise_tools.removed_noise,
            ),
            action(
                process_menu,
                "Export Removed Noise…",
                lambda: dialog.noise_tools.removed_noise(export=True),
            ),
        )
    )
    process_menu.addSeparator()
    for label, name in (
        ("Fade…", "Fade"),
        ("Equalize…", "Equalizer"),
        ("Reverse", "Reverse"),
        ("Gain…", "Gain"),
        ("Channel Operations…", "Channel operations"),
        ("Echo…", "Echo"),
        ("Reverb…", "Reverb"),
        ("Phaser…", "Phaser"),
        ("Flanger…", "Flanger"),
    ):
        action(
            process_menu,
            label,
            lambda name=name: dialog.commands.effect(name),
            edit=True,
        )
    action(analysis_menu, "Detected pops…", dialog.commands.show_pops)
    return bar
