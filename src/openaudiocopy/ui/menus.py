"""Menu definitions, command names and keyboard shortcuts for the main window."""

from dataclasses import dataclass

from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import QMainWindow, QMenu

from openaudiocopy.ui.availability import (
    FeatureMenu,
    command_reason,
    mark_unimplemented,
)


@dataclass(frozen=True)
class Command:
    name: str
    text: str
    shortcut: str = ""
    requires_disc: bool = False


@dataclass(frozen=True)
class Menu:
    text: str
    items: tuple[Command | Menu | None, ...]


def extraction_menu(text: str, prefix: str, shortcut: str = "") -> Menu:
    return Menu(
        text,
        (
            Command(f"{prefix}_wav", "Uncompressed...", shortcut, True),
            Command(
                f"{prefix}_compressed",
                "Compressed...",
                f"Shift+{shortcut}" if shortcut else "",
                True,
            ),
        ),
    )


MENUS = (
    Menu(
        "&OAC",
        (
            Command("settings_eac", "&OAC Options...", "F9"),
            Command("settings_drive", "&Drive Options...", "F10"),
            Command("playback_options", "Playback Options..."),
            Command("hardware_drives", "Load Audio CD..."),
            Command("settings_compression", "&Compression Options...", "F11"),
            Command("settings_database", "&Database Options...", "F12"),
            Command("settings_editor", "&WAV Editor Options...", "Alt+Q"),
            None,
            Command("wizard", "Configuration Wizard..."),
            Menu(
                "Profiles",
                (
                    Command("load_profile", "Load Profile...", "Shift+F1"),
                    Command("save_profile", "Save Profile...", "Shift+F2"),
                    Command("import_profile", "Import Profile..."),
                ),
            ),
            None,
            Command("quit", "E&xit", "Alt+F4"),
        ),
    ),
    Menu(
        "&Edit",
        (
            Command("select_all", "Select &All", "Ctrl+A", True),
            Command("invert_selection", "&Invert Selection", "Ctrl+I", True),
            None,
            Command("rename", "Rename Track", "F2", True),
            None,
            Command("shuffle", "S&huffle", "Ctrl+H", True),
            Menu(
                "&Sort",
                (
                    Command("sort_number", "By &Tracknumber", "Ctrl+S", True),
                    Command("sort_title", "By &Name", "Ctrl+N", True),
                    Command("sort_length", "By &Length", "Ctrl+L", True),
                ),
            ),
        ),
    ),
    Menu(
        "&Action",
        (
            extraction_menu("&Copy Selected Tracks", "copy", "F5"),
            extraction_menu("Test && C&opy Selected Tracks", "test_copy", "F6"),
            extraction_menu("Copy Range", "range", "F7"),
            Command("test_tracks", "&Test Selected Tracks", "F8", True),
            extraction_menu("Copy &Image && Create CUE Sheet", "image", "Alt+F7"),
            extraction_menu("Test && Copy Image && Create CUE Sheet", "test_image"),
            extraction_menu("Catalog Selected Trac&ks", "catalog", "Alt+F"),
            extraction_menu("Copy Selected Tracks Index-&Based", "indices", "Alt+X"),
            None,
            Command("detect_gaps", "&Detect Gaps", "F4", True),
            Command("test_gaps", "Test &Gaps On Silence", "F3", True),
            Command("hidden_audio", "Hidden Audio Before Track 1…", requires_disc=True),
            Command("pre_emphasis", "Detect Pre-emphasis…", requires_disc=True),
            Menu(
                "Create CUE &Sheet",
                (
                    Command(
                        "cue_current", "C&urrent Gap Settings...", requires_disc=True
                    ),
                    None,
                    Command("cue_single", "&Single WAV File...", "Alt+S", True),
                    Command(
                        "cue_noncompliant",
                        "Multiple WAV Files With Gaps... (Noncompliant)",
                        requires_disc=True,
                    ),
                    Command(
                        "cue_leftout",
                        "Multiple WAV Files With &Leftout Gaps...",
                        "Alt+M",
                        True,
                    ),
                    Command(
                        "cue_corrected",
                        "Multiple WAV Files With &Corrected Gaps...",
                        "Alt+O",
                        True,
                    ),
                ),
            ),
            None,
            Command("gaps_leave", "L&eave Out Gaps"),
            Command("gaps_previous", "&Append Gaps To Previous Track (default)"),
            Command("gaps_next", "A&ppend Gaps To Next Track"),
        ),
    ),
    Menu(
        "&Database",
        (
            Command("cd_information", "&Edit CD Information...", "Alt+L", True),
            Command(
                "extended_information",
                "Edit Extended &Track Information...",
                "Alt+T",
                True,
            ),
            Command(
                "clear_metadata", "Clear Actual CD &Information...", "Shift+Del", True
            ),
            Menu(
                "Clear &Actual CRC values",
                (
                    Command("clear_read_crc", "Read CRC", requires_disc=True),
                    Command("clear_test_crc", "Test CRC", requires_disc=True),
                    Command("clear_both_crcs", "Both CRCs", requires_disc=True),
                ),
            ),
            Menu(
                "Tr&ansform Actual CD Information",
                (
                    Command(
                        "title_case", "&Upper All First Characters", requires_disc=True
                    ),
                    Command("lower_case", "&Lower All Characters", requires_disc=True),
                    Command(
                        "split_artist",
                        "&Transform '-' To '/'    [ Artist / Title ]",
                        requires_disc=True,
                    ),
                    Command(
                        "swap_artist", "&Exchange Artist <-> Title", requires_disc=True
                    ),
                    Command(
                        "trim_spaces", "&Remove Unwanted Spaces", requires_disc=True
                    ),
                ),
            ),
            None,
            Menu(
                "&Get CD Information From",
                (
                    Command("get_metadata", "&Metadata Provider", "Alt+G", True),
                    Command("get_cdtext", "CD-&TEXT", requires_disc=True),
                    Command("import_cdt", ".CDT &File…", requires_disc=True),
                    Command("paste_metadata", "&Clipboard", "Shift+Ctrl+V", True),
                ),
            ),
            Command("batch_metadata", "&Process Batch Metadata Queries", "Alt+P"),
            Command("submit_metadata", "&Submit CD Information...", "Alt+U", True),
            Menu(
                "Export CD Information To",
                (
                    Command("copy_metadata", "&Clipboard", "Ctrl+D", True),
                    Command("export_text", "&Text File...", requires_disc=True),
                    Command("export_db_text", "&DB Text File...", requires_disc=True),
                    Command("export_csv", "&CSV File...", requires_disc=True),
                    Command("export_cdt", "&.CDT File", requires_disc=True),
                ),
            ),
            Menu(
                "Export Whole Database To",
                (Command("export_library_db_text", "&DB Text File..."),),
            ),
            Command("browse_database", "&Browse Database..."),
            Command("import_database", "Import &Database..."),
            None,
            Command("accuraterip_submit", "Send Accurate&Rip Results..."),
        ),
    ),
    Menu(
        "&Tools",
        (
            Command("write_disc", "&Write CD-R...", "Alt+W"),
            Command("copy_disc", "Cop&y CD...", "Alt+Y"),
            Command("writer_calibration", "Calibrate Writer Offset..."),
            None,
            Command("process_wav", "&Process WAV...", "Ctrl+E"),
            Command("compare_wavs", "&Compare WAVs...", "Ctrl+W"),
            Menu(
                "&Split WAV By CUE Sheet",
                (
                    Command("split_with_gaps", "With &Gaps"),
                    Command("split_corrected", "With Gaps &Corrected"),
                    Command("split_without_gaps", "&Leave Out Gaps"),
                    Command("split_indices", "Individual &Indices"),
                ),
            ),
            Command("remove_tao_gaps", "Remove &Gaps from TAO Images"),
            None,
            Command("record_wav", "&Record WAV...", "Alt+R"),
            Command("loop_record", "&Loop Record WAV...", "Alt+Z"),
            None,
            Command("compress_wavs", "C&ompress WAVs...", "Alt+V"),
            Command("decompress", "&Decompress...", "Alt+B"),
            Command("tag_files", "Edit Tags and Filenames..."),
            Command("replay_gain", "ReplayGain..."),
            Command("verify_rips", "Verify Saved Rips..."),
            None,
            Command("compression_queue", "Co&mpression Queue Control Center", "Ctrl+Q"),
            Command("saved_extractions", "Saved Extractions..."),
        ),
    ),
    Menu(
        "&Help",
        (
            Command("about", "&About OpenAudioCopy..."),
            None,
            Command("help", "&Help", "F1"),
            Menu(
                "App Data",
                (
                    Command("open_settings_folder", "Settings"),
                    Command("open_library_folder", "Library"),
                    Command("open_cache_folder", "Cache"),
                ),
            ),
            None,
            Command("virtual_disc", "Virtual CD drive…"),
            Command("empty_disc", "Remove loaded disc"),
            Command("accuraterip_configure", "Configure AccurateRip..."),
        ),
    ),
)


class MenuBar:
    def __init__(self, window: QMainWindow) -> None:
        self.actions: dict[str, QAction] = {}
        self.disc_actions: list[QAction] = []
        self.window = window
        self.menus: list[FeatureMenu] = []

        for definition in MENUS:
            menu = FeatureMenu(definition.text, window)
            window.menuBar().addMenu(menu)
            self.menus.append(menu)
            self._populate(menu, definition.items)

        self.gaps = QActionGroup(window)
        self.gaps.setExclusive(True)

        for name in ("gaps_leave", "gaps_previous", "gaps_next"):
            self.actions[name].setCheckable(True)
            self.gaps.addAction(self.actions[name])

        self.actions["gaps_previous"].setChecked(True)

    def _populate(self, menu: QMenu, items: tuple[Command | Menu | None, ...]) -> None:
        menu.setToolTipsVisible(True)

        for item in items:
            if item is None:
                menu.addSeparator()
            elif isinstance(item, Menu):
                submenu = FeatureMenu(item.text, menu)
                menu.addMenu(submenu)
                self._populate(submenu, item.items)
            else:
                action = QAction(item.text, self.window)
                action.setObjectName(item.name)
                action.setMenuRole(
                    {
                        "about": QAction.MenuRole.AboutRole,
                        "quit": QAction.MenuRole.QuitRole,
                    }.get(item.name, QAction.MenuRole.NoRole)
                )

                if item.shortcut:
                    action.setShortcut(QKeySequence(item.shortcut))

                self.actions[item.name] = action

                if item.requires_disc:
                    self.disc_actions.append(action)

                menu.addAction(action)

    def refresh_status(self, *, demonstration: bool = False) -> None:
        for name, action in self.actions.items():
            mark_unimplemented(
                action, command_reason(name, demonstration=demonstration)
            )

        for menu in self.menus:
            menu.refresh_status()

    def set_disc_available(self, available: bool) -> None:
        for action in self.disc_actions:
            action.setEnabled(available)
