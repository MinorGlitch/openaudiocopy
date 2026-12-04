"""Editor commands share the dialog's state and ordinary Qt menus.

Each command has a name in the shortcut catalog, which gives its keys.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenuBar

from openaudiocopy.core.shortcuts import Scope
from openaudiocopy.ui.shortcuts import bind_shortcuts

if TYPE_CHECKING:
    from .window import EditorWindow


@dataclass(frozen=True)
class EditorCommand:
    name: str
    text: str
    run: Callable[[EditorWindow], None]
    # Changes the audio, so it waits while there is none to change.
    edit: bool = False


def _effect(name: str, *, whole_file: bool = False) -> Callable[[EditorWindow], None]:
    return lambda dialog: dialog.commands.effect(name, whole_file=whole_file)


type MenuItems = tuple[EditorCommand | None, ...]

EDITOR_MENUS: tuple[tuple[str, MenuItems], ...] = (
    (
        "File",
        (
            EditorCommand("open", "Open…", lambda d: d.open_file()),
            EditorCommand(
                "open_example", "Open example audio", lambda d: d.load_example()
            ),
            EditorCommand("save", "Save", lambda d: d.save_file(), edit=True),
            EditorCommand(
                "save_as", "Save as…", lambda d: d.save_file(save_as=True), edit=True
            ),
            EditorCommand(
                "export_selection",
                "Export selection…",
                lambda d: d.save_file(selection=True),
                edit=True,
            ),
            EditorCommand(
                "export_spectrogram",
                "Export spectrogram…",
                lambda d: d.export_spectrogram(),
            ),
            EditorCommand(
                "copy_view", "Copy view to clipboard", lambda d: d.copy_view()
            ),
            None,
            EditorCommand(
                "load_noise_profile",
                "Load Noise Profile…",
                lambda d: d.noise_tools.load_profile(),
            ),
            EditorCommand(
                "save_noise_profile",
                "Save Noise Profile…",
                lambda d: d.noise_tools.save_profile(),
            ),
            None,
            EditorCommand("close", "Close", lambda d: d.reject()),
        ),
    ),
    (
        "Edit",
        (
            EditorCommand("undo", "Undo", lambda d: d.commands.undo()),
            EditorCommand("redo", "Redo", lambda d: d.commands.redo()),
            EditorCommand("cut", "Cut", lambda d: d.commands.copy(cut=True), edit=True),
            EditorCommand("copy", "Copy", lambda d: d.commands.copy()),
            EditorCommand("paste", "Paste", lambda d: d.commands.paste(), edit=True),
            EditorCommand(
                "paste_mix", "Paste Mix…", lambda d: d.clipboard_tools.mix(), edit=True
            ),
            EditorCommand(
                "find_replace",
                "Find & Replace…",
                lambda d: d.clipboard_tools.find_replace(),
                edit=True,
            ),
            EditorCommand("delete", "Delete", lambda d: d.commands.delete(), edit=True),
            EditorCommand("select_all", "Select all", lambda d: d.select_all()),
            EditorCommand(
                "select_peak", "Select Peak Range", lambda d: d.commands.find_peak()
            ),
            EditorCommand(
                "play_peak",
                "Play Peak Range",
                lambda d: d.commands.find_peak(play=True),
            ),
            EditorCommand(
                "insert_silence",
                "Insert silence…",
                lambda d: d.commands.insert_silence(),
                edit=True,
            ),
        ),
    ),
    (
        "Process File",
        (
            EditorCommand(
                "normalize",
                "Normalize…",
                _effect("Normalize", whole_file=True),
                edit=True,
            ),
            EditorCommand(
                "dc_offset",
                "Correct DC Offset…",
                _effect("Remove DC offset", whole_file=True),
                edit=True,
            ),
        ),
    ),
    (
        "Process Selection",
        (
            EditorCommand(
                "remove_glitches",
                "Remove Glitches…",
                _effect("Repair glitches"),
                edit=True,
            ),
            EditorCommand(
                "detect_pops", "Detect Pops…", lambda d: d.commands.find_pops()
            ),
            EditorCommand(
                "interpolate",
                "Interpolate Selection",
                _effect("Interpolate"),
                edit=True,
            ),
            EditorCommand(
                "replace_frequencies",
                "Replace Frequencies",
                _effect("Replace Frequencies"),
                edit=True,
            ),
            EditorCommand("smooth", "Smooth Selection", _effect("Smooth"), edit=True),
            None,
            EditorCommand(
                "capture_noise",
                "Get Noise Profile from Selection",
                lambda d: d.commands.capture_noise(),
            ),
            EditorCommand(
                "reduce_noise",
                "Reduce Noise…",
                _effect("Noise reduction"),
                edit=True,
            ),
            EditorCommand(
                "listen_removed_noise",
                "Listen to Removed Noise",
                lambda d: d.noise_tools.removed_noise(),
            ),
            EditorCommand(
                "export_removed_noise",
                "Export Removed Noise…",
                lambda d: d.noise_tools.removed_noise(export=True),
            ),
            None,
            EditorCommand("fade", "Fade…", _effect("Fade"), edit=True),
            EditorCommand("equalize", "Equalize…", _effect("Equalizer"), edit=True),
            EditorCommand("reverse", "Reverse", _effect("Reverse"), edit=True),
            EditorCommand("gain", "Gain…", _effect("Gain"), edit=True),
            EditorCommand(
                "channel_operations",
                "Channel Operations…",
                _effect("Channel operations"),
                edit=True,
            ),
            EditorCommand("echo", "Echo…", _effect("Echo"), edit=True),
            EditorCommand("reverb", "Reverb…", _effect("Reverb"), edit=True),
            EditorCommand("phaser", "Phaser…", _effect("Phaser"), edit=True),
            EditorCommand("flanger", "Flanger…", _effect("Flanger"), edit=True),
        ),
    ),
    (
        "Analyze",
        (
            EditorCommand(
                "detected_pops", "Detected pops…", lambda d: d.commands.show_pops()
            ),
        ),
    ),
)


def editor_menus(dialog: EditorWindow) -> QMenuBar:
    bar = QMenuBar(dialog)
    actions: dict[str, QAction] = {}

    for title, items in EDITOR_MENUS:
        menu = bar.addMenu(title)
        assert menu is not None
        for item in items:
            if item is None:
                menu.addSeparator()
                continue

            action = menu.addAction(item.text)
            assert action is not None
            action.triggered.connect(lambda _checked=False, run=item.run: run(dialog))
            if item.edit:
                dialog.edit_actions.append(action)
            actions[item.name] = action

    # Commands whose state the dialog keeps up to date.
    dialog.noise_save_action = actions["save_noise_profile"]
    dialog.undo_action = actions["undo"]
    dialog.redo_action = actions["redo"]
    dialog.paste_action = actions["paste"]
    dialog.clipboard_actions.extend((actions["paste_mix"], actions["find_replace"]))
    dialog.noise_preview_actions.extend(
        (actions["listen_removed_noise"], actions["export_removed_noise"])
    )

    bind_shortcuts(Scope.EDITOR, dialog, actions)
    return bar
