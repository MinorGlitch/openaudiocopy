"""Every command a shortcut can be given, with its default keys.

Main-window defaults come from Exact Audio Copy. Its menus print some keys
that its key table does not contain, and its key table sends a few keys to
other commands than the menus say. Its key table wins. The keys only its
menus print do nothing in EAC; OpenAudioCopy keeps them as additions.

The WAV editor and the CD Layout Editor have no EAC key table, so their
defaults are OpenAudioCopy's own.
"""

from dataclasses import dataclass
from enum import StrEnum


class Scope(StrEnum):
    """A window whose commands share one set of shortcuts."""

    MAIN = "main"
    EDITOR = "editor"
    LAYOUT = "layout"


SCOPE_TITLES = {
    Scope.MAIN: "Main window",
    Scope.EDITOR: "WAV editor",
    Scope.LAYOUT: "CD Layout Editor",
}


@dataclass(frozen=True, slots=True)
class ShortcutCommand:
    scope: Scope
    name: str
    # Keys from EAC's key table, in the order its menus show them.
    eac: tuple[str, ...] = ()
    # Keys EAC's menus print but its key table lacks.
    menu: tuple[str, ...] = ()
    # OpenAudioCopy's own keys.
    oac: tuple[str, ...] = ()
    # The keys on macOS, where the general rule does not fit.
    macos: tuple[str, ...] | None = None

    @property
    def setting_key(self) -> str:
        return f"shortcuts/{self.scope}/{self.name}"


def _commands(
    scope: Scope, entries: tuple[tuple[str, dict[str, tuple[str, ...]]], ...]
) -> tuple[ShortcutCommand, ...]:
    return tuple(ShortcutCommand(scope, name, **keys) for name, keys in entries)


def _none() -> dict[str, tuple[str, ...]]:
    return {}


MAIN_COMMANDS = _commands(
    Scope.MAIN,
    (
        ("settings_eac", {"eac": ("F9",), "macos": ("Ctrl+,", "F9")}),
        ("settings_drive", {"eac": ("F10",)}),
        ("playback_options", _none()),
        ("hardware_drives", _none()),
        ("settings_compression", {"eac": ("F11",)}),
        ("settings_database", {"eac": ("F12",)}),
        ("settings_editor", {"eac": ("Alt+Q",)}),
        ("wizard", _none()),
        ("load_profile", {"menu": ("Shift+F1",)}),
        ("save_profile", {"menu": ("Shift+F2",)}),
        ("import_profile", _none()),
        ("quit", {"menu": ("Alt+F4",), "macos": ("Ctrl+Q",)}),
        ("undo_clear", {"oac": ("Ctrl+Z",)}),
        ("select_all", {"eac": ("Ctrl+A",)}),
        ("invert_selection", {"eac": ("Ctrl+I",)}),
        ("rename", {"eac": ("F2",)}),
        # ⌘H hides the app on macOS.
        ("shuffle", {"eac": ("Ctrl+H",), "macos": ("Ctrl+Shift+H",)}),
        ("sort_number", {"eac": ("Ctrl+S",)}),
        ("sort_title", {"eac": ("Ctrl+N",)}),
        ("sort_length", {"eac": ("Ctrl+L",)}),
        ("copy_wav", {"eac": ("F5",)}),
        ("copy_compressed", {"menu": ("Shift+F5",)}),
        ("test_copy_wav", {"eac": ("F6",)}),
        ("test_copy_compressed", {"menu": ("Shift+F6",)}),
        ("range_wav", {"eac": ("F7",)}),
        ("range_compressed", {"menu": ("Shift+F7",)}),
        ("test_tracks", {"eac": ("F8",)}),
        ("image_wav", {"eac": ("Alt+F7",)}),
        ("image_compressed", {"oac": ("Alt+Shift+F7",)}),
        ("test_image_wav", _none()),
        ("test_image_compressed", _none()),
        ("catalog_wav", {"menu": ("Alt+F",)}),
        ("catalog_compressed", {"menu": ("Alt+Shift+F",)}),
        ("indices_wav", {"menu": ("Alt+X",)}),
        ("indices_compressed", {"menu": ("Alt+Shift+X",)}),
        ("detect_gaps", {"eac": ("F4",)}),
        ("test_gaps", {"eac": ("F3",)}),
        ("hidden_audio", _none()),
        ("pre_emphasis", _none()),
        ("cue_current", _none()),
        ("cue_single", {"eac": ("Alt+S",)}),
        ("cue_noncompliant", _none()),
        ("cue_leftout", {"eac": ("Alt+M",)}),
        ("cue_corrected", {"eac": ("Alt+O",)}),
        ("gaps_leave", _none()),
        ("gaps_previous", _none()),
        ("gaps_next", _none()),
        ("cd_information", {"eac": ("Alt+L",)}),
        ("extended_information", {"eac": ("Alt+T",)}),
        ("clear_metadata", {"eac": ("Shift+Del",)}),
        ("clear_read_crc", _none()),
        ("clear_test_crc", _none()),
        ("clear_both_crcs", _none()),
        ("title_case", _none()),
        ("lower_case", _none()),
        ("split_artist", _none()),
        ("swap_artist", _none()),
        ("trim_spaces", _none()),
        ("get_metadata", {"eac": ("Alt+G",)}),
        ("get_cdtext", _none()),
        ("import_cdplayer", _none()),
        ("import_cdt", _none()),
        ("paste_metadata", {"menu": ("Ctrl+Shift+V",)}),
        # EAC's menu prints Alt+L, which its key table gives Edit CD Information.
        ("get_lyrics", {"eac": ("Alt+Y",)}),
        ("batch_metadata", {"eac": ("Alt+P",)}),
        ("submit_metadata", {"eac": ("Alt+U",)}),
        ("copy_metadata", {"eac": ("Ctrl+D",)}),
        ("export_text", _none()),
        ("export_db_text", _none()),
        ("export_cdplayer", {"eac": ("Alt+I",)}),
        ("export_csv", _none()),
        ("export_cdt", _none()),
        ("export_library_cdplayer", _none()),
        ("export_library_db_text", _none()),
        ("browse_database", _none()),
        ("import_database", _none()),
        ("accuraterip_submit", _none()),
        ("write_disc", {"menu": ("Alt+W",)}),
        # EAC's menu prints Alt+Y here too, but its key table sends Alt+Y to
        # Get Lyrics.
        ("copy_disc", _none()),
        ("writer_calibration", _none()),
        ("print_disc_label", _none()),
        ("process_wav", {"eac": ("Alt+E",), "menu": ("Ctrl+E",)}),
        # ⌘W closes windows on macOS.
        (
            "compare_wavs",
            {"eac": ("Alt+C",), "menu": ("Ctrl+W",), "macos": ("Ctrl+Alt+C",)},
        ),
        ("split_with_gaps", _none()),
        ("split_corrected", _none()),
        ("split_without_gaps", _none()),
        ("split_indices", _none()),
        ("remove_tao_gaps", _none()),
        ("record_wav", {"eac": ("Alt+R",)}),
        ("loop_record", {"menu": ("Alt+Z",)}),
        ("compress_wavs", {"eac": ("Alt+V",)}),
        ("decompress", {"eac": ("Alt+B",)}),
        # EAC's key for its ID3 tag editor.
        ("tag_files", {"eac": ("Alt+A",)}),
        ("replay_gain", _none()),
        ("verify_rips", _none()),
        # ⌘Q quits on macOS, and ⌥⌘Q is WAV Editor Options there.
        (
            "compression_queue",
            {"menu": ("Ctrl+Q",), "macos": ("Ctrl+Alt+Shift+Q",)},
        ),
        ("saved_extractions", _none()),
        ("about", {"eac": ("Ctrl+Alt+Shift+P",)}),
        ("link_website", _none()),
        ("link_manual", _none()),
        ("link_reference", _none()),
        ("link_download", _none()),
        ("link_releases", _none()),
        ("link_development", _none()),
        ("link_accuraterip", _none()),
        ("link_ctdb", _none()),
        ("link_musicbrainz", _none()),
        ("link_gnudb", _none()),
        ("link_lrclib", _none()),
        ("link_lame", _none()),
        ("link_flac", _none()),
        ("link_opus", _none()),
        ("help", {"eac": ("F1",), "macos": ("Ctrl+?",)}),
        ("open_settings_folder", _none()),
        ("open_library_folder", _none()),
        ("open_cache_folder", _none()),
        ("virtual_disc", _none()),
        ("empty_disc", _none()),
        ("accuraterip_configure", _none()),
    ),
)

EDITOR_COMMANDS = _commands(
    Scope.EDITOR,
    (
        ("open", {"oac": ("Ctrl+O",)}),
        ("open_example", _none()),
        ("save", {"oac": ("Ctrl+S",)}),
        ("save_as", {"oac": ("Ctrl+Shift+S",)}),
        ("export_selection", _none()),
        ("export_spectrogram", _none()),
        ("copy_view", {"oac": ("Ctrl+Shift+C",)}),
        ("load_noise_profile", _none()),
        ("save_noise_profile", _none()),
        ("close", {"oac": ("Ctrl+W",)}),
        ("undo", {"oac": ("Ctrl+Z",)}),
        ("redo", {"oac": ("Ctrl+Shift+Z",)}),
        ("cut", {"oac": ("Ctrl+X",)}),
        ("copy", {"oac": ("Ctrl+C",)}),
        ("paste", {"oac": ("Ctrl+V",)}),
        ("paste_mix", _none()),
        ("find_replace", _none()),
        ("delete", {"oac": ("Backspace",)}),
        ("select_all", {"oac": ("Ctrl+A",)}),
        ("select_peak", _none()),
        ("play_peak", _none()),
        ("insert_silence", _none()),
        ("normalize", _none()),
        ("dc_offset", _none()),
        ("remove_glitches", _none()),
        ("detect_pops", _none()),
        ("interpolate", _none()),
        ("replace_frequencies", _none()),
        ("smooth", _none()),
        ("capture_noise", _none()),
        ("reduce_noise", _none()),
        ("listen_removed_noise", _none()),
        ("export_removed_noise", _none()),
        ("fade", _none()),
        ("equalize", _none()),
        ("reverse", _none()),
        ("gain", _none()),
        ("channel_operations", _none()),
        ("echo", _none()),
        ("reverb", _none()),
        ("phaser", _none()),
        ("flanger", _none()),
        ("detected_pops", _none()),
    ),
)

LAYOUT_COMMANDS = _commands(
    Scope.LAYOUT,
    (
        ("new", {"oac": ("Ctrl+N",)}),
        ("open", {"oac": ("Ctrl+O",)}),
        ("save_cue", {"oac": ("Ctrl+S",)}),
        ("save_project", {"oac": ("Ctrl+Shift+S",)}),
        ("edit_cue", _none()),
        ("close", {"oac": ("Ctrl+W",)}),
        ("append", _none()),
        ("append_pregaps", _none()),
        ("append_indices", _none()),
        ("edit", _none()),
        ("track_properties", _none()),
        ("remove", _none()),
        ("up", _none()),
        ("down", _none()),
        ("information", _none()),
        ("append_gap", _none()),
        ("write", _none()),
        ("media", _none()),
        ("capacity", _none()),
        ("import_disc_types", _none()),
        ("quick_erase", _none()),
        ("erase", _none()),
    ),
)

COMMANDS = MAIN_COMMANDS + EDITOR_COMMANDS + LAYOUT_COMMANDS
BY_KEY = {(command.scope, command.name): command for command in COMMANDS}


def scope_commands(scope: Scope) -> tuple[ShortcutCommand, ...]:
    return tuple(command for command in COMMANDS if command.scope is scope)
