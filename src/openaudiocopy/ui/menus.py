"""Menu definitions and command names for the main window.

Their keys come from the shortcut catalog (core/shortcuts), so they can be
changed in the Shortcuts options.
"""

from dataclasses import dataclass

from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QMainWindow, QMenu

from openaudiocopy.core.shortcuts import Scope
from openaudiocopy.ui.availability import (
    FeatureMenu,
    command_reason,
    mark_unimplemented,
)
from openaudiocopy.ui.internet_links import INTERNET_LINKS
from openaudiocopy.ui.shortcuts import bind_shortcuts


@dataclass(frozen=True)
class Command:
    name: str
    text: str
    requires_disc: bool = False


@dataclass(frozen=True)
class Menu:
    text: str
    items: tuple[Command | Menu | None, ...]


def extraction_menu(text: str, prefix: str) -> Menu:
    return Menu(
        text,
        (
            Command(f"{prefix}_wav", "Uncompressed...", requires_disc=True),
            Command(f"{prefix}_compressed", "Compressed...", requires_disc=True),
        ),
    )


MENUS = (
    Menu(
        "&OAC",
        (
            Command("settings_eac", "&OAC Options..."),
            Command("settings_drive", "&Drive Options..."),
            Command("playback_options", "Playback Options..."),
            Command("hardware_drives", "Load Audio CD..."),
            Command("settings_compression", "&Compression Options..."),
            Command("settings_database", "&Database Options..."),
            Command("settings_editor", "&WAV Editor Options..."),
            None,
            Command("wizard", "Configuration Wizard..."),
            Menu(
                "Profiles",
                (
                    Command("load_profile", "Load Profile..."),
                    Command("save_profile", "Save Profile..."),
                    Command("import_profile", "Import Profile..."),
                ),
            ),
            None,
            Command("quit", "E&xit"),
        ),
    ),
    Menu(
        "&Edit",
        (
            Command("undo_clear", "&Undo Clear CD Information"),
            None,
            Command("select_all", "Select &All", requires_disc=True),
            Command("invert_selection", "&Invert Selection", requires_disc=True),
            None,
            Command("rename", "Rename Track", requires_disc=True),
            None,
            Command("shuffle", "S&huffle", requires_disc=True),
            Menu(
                "&Sort",
                (
                    Command("sort_number", "By &Tracknumber", requires_disc=True),
                    Command("sort_title", "By &Name", requires_disc=True),
                    Command("sort_length", "By &Length", requires_disc=True),
                ),
            ),
        ),
    ),
    Menu(
        "&Action",
        (
            extraction_menu("&Copy Selected Tracks", "copy"),
            extraction_menu("Test && C&opy Selected Tracks", "test_copy"),
            extraction_menu("Copy Range", "range"),
            Command("test_tracks", "&Test Selected Tracks", requires_disc=True),
            extraction_menu("Copy &Image && Create CUE Sheet", "image"),
            extraction_menu("Test && Copy Image && Create CUE Sheet", "test_image"),
            extraction_menu("Catalog Selected Trac&ks", "catalog"),
            extraction_menu("Copy Selected Tracks Index-&Based", "indices"),
            None,
            Command("detect_gaps", "&Detect Gaps", requires_disc=True),
            Command("test_gaps", "Test &Gaps On Silence", requires_disc=True),
            Command("hidden_audio", "Hidden Audio Before Track 1…", requires_disc=True),
            Command("pre_emphasis", "Detect Pre-emphasis…", requires_disc=True),
            Menu(
                "Create CUE &Sheet",
                (
                    Command(
                        "cue_current", "C&urrent Gap Settings...", requires_disc=True
                    ),
                    None,
                    Command("cue_single", "&Single WAV File...", requires_disc=True),
                    Command(
                        "cue_noncompliant",
                        "Multiple WAV Files With Gaps... (Noncompliant)",
                        requires_disc=True,
                    ),
                    Command(
                        "cue_leftout",
                        "Multiple WAV Files With &Leftout Gaps...",
                        requires_disc=True,
                    ),
                    Command(
                        "cue_corrected",
                        "Multiple WAV Files With &Corrected Gaps...",
                        requires_disc=True,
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
            Command("cd_information", "&Edit CD Information...", requires_disc=True),
            Command(
                "extended_information",
                "Edit Extended &Track Information...",
                requires_disc=True,
            ),
            Command(
                "clear_metadata", "Clear Actual CD &Information...", requires_disc=True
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
                    Command("get_metadata", "&Metadata Provider", requires_disc=True),
                    Command("get_cdtext", "CD-&TEXT", requires_disc=True),
                    Command("import_cdplayer", "CD&PLAYER.INI", requires_disc=True),
                    Command("import_cdt", ".CDT &File…", requires_disc=True),
                    Command("paste_metadata", "&Clipboard", requires_disc=True),
                ),
            ),
            Command(
                "get_lyrics",
                "Get &Lyrics From Metadata Provider",
                requires_disc=True,
            ),
            Command("batch_metadata", "&Process Batch Metadata Queries"),
            Command(
                "submit_metadata",
                "&Submit CD Information To Metadata Provider",
                requires_disc=True,
            ),
            Menu(
                "Export CD Information To",
                (
                    Command("copy_metadata", "&Clipboard", requires_disc=True),
                    Command("export_text", "&Text File...", requires_disc=True),
                    Command("export_db_text", "&DB Text File...", requires_disc=True),
                    Command("export_cdplayer", "CD&PLAYER.INI", requires_disc=True),
                    Command("export_csv", "&CSV File...", requires_disc=True),
                    Command("export_cdt", "&.CDT File", requires_disc=True),
                ),
            ),
            Menu(
                "Export Whole Database To",
                (
                    Command("export_library_cdplayer", "CD&PLAYER.INI"),
                    Command("export_library_db_text", "&DB Text File..."),
                ),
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
            Command("write_disc", "&Write CD-R..."),
            Command("copy_disc", "Cop&y CD..."),
            Command("writer_calibration", "Calibrate Writer Offset..."),
            Command("print_disc_label", "Print Disc &Label..."),
            None,
            Command("process_wav", "&Process WAV..."),
            Command("compare_wavs", "&Compare WAVs..."),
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
            Command("record_wav", "&Record WAV..."),
            Command("loop_record", "&Loop Record WAV..."),
            None,
            Command("compress_wavs", "C&ompress WAVs..."),
            Command("decompress", "&Decompress..."),
            Command("tag_files", "Edit Tags and Filenames..."),
            Command("replay_gain", "ReplayGain..."),
            Command("verify_rips", "Verify Saved Rips..."),
            None,
            Command("compression_queue", "Co&mpression Queue Control Center"),
            Command("saved_extractions", "Saved Extractions..."),
        ),
    ),
    Menu(
        "&Help",
        (
            Command("about", "&About OpenAudioCopy..."),
            Menu(
                "&Internet Links",
                tuple(Command(link.command, link.text) for link in INTERNET_LINKS),
            ),
            None,
            Command("help", "&Help"),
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


# What beginner mode leaves out of the main menu, as EAC does: submenus by
# their text, and commands.
BEGINNER_HIDDEN_MENUS = frozenset(
    {
        "Catalog Selected Trac&ks",
        "Copy Selected Tracks Index-&Based",
        "&Split WAV By CUE Sheet",
    }
)
BEGINNER_HIDDEN_COMMANDS = frozenset(
    {
        "detect_gaps",
        "test_gaps",
        "cue_current",
        "cue_leftout",
        "cue_corrected",
        "gaps_leave",
        "gaps_previous",
        "gaps_next",
    }
)
# Beginner mode's names for commands it keeps. Its one CUE sheet for several
# files appends each gap to the track before it, as the default does.
BEGINNER_TEXTS = {"cue_noncompliant": "Multiple Track WAV Files..."}


class MenuBar:
    def __init__(self, window: QMainWindow) -> None:
        self.actions: dict[str, QAction] = {}
        self.disc_actions: list[QAction] = []
        self.window = window
        self.menus: list[FeatureMenu] = []
        self.submenus: dict[str, FeatureMenu] = {}
        self.beginner = False

        for definition in MENUS:
            menu = FeatureMenu(definition.text, window)
            window.menuBar().addMenu(menu)
            self.menus.append(menu)
            self._populate(menu, definition.items)

        # Beginner mode's single Split WAV by CUE Sheet, which splits with
        # the gaps, in place of the submenu.
        self.split_wav = QAction("Split WAV by CUE Sheet", window)
        self.split_wav.setObjectName("beginner_split_wav")
        self.split_wav.setVisible(False)
        self.split_wav.triggered.connect(self.actions["split_with_gaps"].trigger)
        split_menu = self.submenus["&Split WAV By CUE Sheet"]
        parent = split_menu.parent()
        assert isinstance(parent, QMenu)
        parent.insertAction(split_menu.menuAction(), self.split_wav)

        self.gaps = QActionGroup(window)
        self.gaps.setExclusive(True)

        for name in ("gaps_leave", "gaps_previous", "gaps_next"):
            self.actions[name].setCheckable(True)
            self.gaps.addAction(self.actions[name])

        self.actions["gaps_previous"].setChecked(True)
        bind_shortcuts(Scope.MAIN, window, self.actions)

    def _populate(self, menu: QMenu, items: tuple[Command | Menu | None, ...]) -> None:
        menu.setToolTipsVisible(True)

        for item in items:
            if item is None:
                menu.addSeparator()
            elif isinstance(item, Menu):
                submenu = FeatureMenu(item.text, menu)
                menu.addMenu(submenu)
                self.submenus[item.text] = submenu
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
                self.actions[item.name] = action

                if item.requires_disc:
                    self.disc_actions.append(action)

                menu.addAction(action)

    def set_beginner(self, beginner: bool) -> None:
        """Show beginner mode's menus, or all commands again.

        A hidden command's keys do nothing, as in EAC's beginner mode.
        """
        self.beginner = beginner
        for text in BEGINNER_HIDDEN_MENUS:
            self.submenus[text].menuAction().setVisible(not beginner)
        for name in BEGINNER_HIDDEN_COMMANDS:
            self.actions[name].setVisible(not beginner)
        self.split_wav.setVisible(beginner)

        for name, text in BEGINNER_TEXTS.items():
            action = self.actions[name]
            if action.property("fullText") is None:
                action.setProperty("fullText", action.text())
            action.setText(text if beginner else action.property("fullText"))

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
