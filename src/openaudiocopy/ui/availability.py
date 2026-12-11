"""Visible implementation status, independent of temporary enabled/disabled state.

Only commands with working behavior belong in IMPLEMENTED_COMMANDS. Remove a
setting's marker when the engine actually consumes it, not just when it saves.
"""

from typing import Protocol, cast

from PySide6.QtGui import QAction, QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication, QMenu, QStyle, QStyleOptionMenuItem, QWidget

from openaudiocopy.core.shortcuts import COMMANDS as SHORTCUT_COMMANDS
from openaudiocopy.ui.internet_links import INTERNET_LINKS


def unimplemented_color(palette: QPalette) -> QColor:
    return QColor(
        "#ff9b91"
        if palette.color(QPalette.ColorRole.Window).lightnessF() < 0.5
        else "#b42318"
    )


def refresh_marker_palette(widget: QWidget) -> None:
    original = widget.property("implementationBasePalette")
    if not isinstance(original, QPalette):
        return

    palette = QPalette(original)

    if widget.property("unimplemented"):
        color = unimplemented_color(QApplication.palette())

        for role in (
            QPalette.ColorRole.WindowText,
            QPalette.ColorRole.Text,
            QPalette.ColorRole.ButtonText,
        ):
            palette.setColor(role, color)

    widget.setPalette(palette)


SETTINGS_PENDING = "Not implemented: this setting has no effect yet."
PREVIEW_ONLY = "Preview only: no audio is processed or verified."

IMPLEMENTED_SETTINGS = frozenset(
    {
        "editor/general/follow_playback",
        "editor/general/temporary_path",
        "extraction/lock_tray",
        "extraction/skip_errors",
        "extraction/limit_duration",
        "extraction/duration_multiplier",
        "extraction/cool_drive",
        "extraction/cool_interval",
        "extraction/cool_duration",
        "general/eject",
        "general/ask_overwrite",
        "general/offer_power_action",
        "general/power_action",
        "general/beep",
        "general/handle_unknown_cd",
        "general/unknown_cd_action",
        "naming/scheme",
        "naming/various_scheme",
        "naming/use_various_scheme",
        "naming/replace_spaces",
        "naming/folder",
        "naming/various_folder",
        "naming/use_various_folder",
        "naming/image",
        "naming/cue",
        "id3/v2",
        "id3/version",
        "id3/padding_kb",
        "id3/text",
        "id3/v1",
        "id3/v1_1",
        "id3/track_total",
        "id3/repeated",
        "id3/unsynchronisation",
        "id3/cover",
        "id3/cover_to_folder",
        "id3/cover_name",
        "comment/mode",
        "comment/text",
        "naming/replace/quote",
        "naming/replace/backslash",
        "naming/replace/slash",
        "naming/replace/colon",
        "naming/replace/question",
        "naming/replace/asterisk",
        "naming/replace/less",
        "naming/replace/greater",
        "naming/replace/bar",
        "naming/replace/custom1_character",
        "naming/replace/custom1_text",
        "naming/replace/custom2_character",
        "naming/replace/custom2_text",
        "naming/replace/custom3_character",
        "naming/replace/custom3_text",
        "metadata/musicbrainz/contact",
        "metadata/provider/name",
        "metadata/provider/offline",
        "metadata/gnudb/email",
        "metadata/clear_base_name",
        "metadata/lyrics/server",
        "metadata/gd3/username",
        "metadata/gd3/password",
        "metadata/gd3/eac_subscription",
        "metadata/ctdb/search",
        "network/proxy/enabled",
        "network/proxy/host",
        "network/proxy/port",
        "network/proxy/authentication",
        "network/proxy/username",
        "network/proxy/password",
        "database/export_line",
        "general/theme",
        "general/appearance",
        "directories/path",
        "directories/mode",
        "drive/extraction/mode",
        "drive/extraction/disable_cache",
        "drive/extraction/accurate_stream",
        "drive/extraction/audio_cache",
        "drive/extraction/c2_errors",
        "drive/gaps/method",
        "drive/gaps/accuracy",
        "extraction/recovery_quality",
        "drive/offset/mode",
        "drive/offset/read_samples",
        "drive/offset/combined_samples",
        "drive/offset/accuraterip",
        "drive/offset/overread",
        "drive/offset/speed_kbps",
        "drive/offset/reduce_speed",
        "drive/read/spin_up",
        "drive/read/command",
        "drive/read/method",
        "drive/read/big_endian",
        "drive/read/swap_channels",
        "drive/read/cd_text",
        "drive/read/vendor_commands",
        "general/show_status",
        "general/display_frames",
        "tools/create_cue",
        "tools/playlist",
        "tools/playlist_extended",
        "tools/playlist_utf8",
        "tools/cue_codes",
        "tools/cue_cd_text",
        "tools/cue_encoding",
        "tools/write_report",
        "tools/report_checksum",
        "tools/eac_log_compatibility",
        "tools/private_report_paths",
        "verification/online",
        "verification/ctdb",
        "verification/ctdb_repair",
        "verification/ctdb_submit",
        "verification/ctdb_submit_review",
        "extraction/fill_missing_samples",
        "extraction/sync_track_junctions",
        "tools/beginner_mode",
        "encoding/keep_wave",
        "encoding/workers",
        "extraction/trim_silence",
        "normalization/enabled",
        "normalization/target",
        "normalization/lower_threshold",
        "normalization/upper_threshold",
        "catalog/start",
        "catalog/length",
        "catalog/fade_in",
        "catalog/fade_out",
        "write/uppercase",
        "write/append_gap",
        "write/copy_delete_image",
        "write/copy_ask_before_writing",
        "write/include_artist",
        "write/disable_copy_flag",
        "drive/writer/eject_mode",
        "drive/writer/write_codes",
        "drive/writer/write_cd_text",
        *(command.setting_key for command in SHORTCUT_COMMANDS),
    }
)

IMPLEMENTED_COMMANDS = frozenset(
    {
        "settings_eac",
        "settings_drive",
        "settings_compression",
        "settings_database",
        "settings_editor",
        "wizard",
        "hidden_audio",
        "pre_emphasis",
        "get_cdtext",
        "import_cdt",
        "export_cdt",
        "remove_tao_gaps",
        "compare_wavs",
        "process_wav",
        "record_wav",
        "write_disc",
        "copy_disc",
        "writer_calibration",
        "loop_record",
        "tag_files",
        "replay_gain",
        "verify_rips",
        "compress_wavs",
        "decompress",
        "playback_options",
        "split_with_gaps",
        "split_corrected",
        "split_without_gaps",
        "split_indices",
        "quit",
        "demo_disc",
        "virtual_disc",
        "hardware_drives",
        "accuraterip_configure",
        # The window explains why AccurateRip takes no results from OAC.
        "accuraterip_submit",
        "empty_disc",
        "about",
        "help",
        *(link.command for link in INTERNET_LINKS),
        "open_settings_folder",
        "open_library_folder",
        "open_cache_folder",
        "select_all",
        "invert_selection",
        "rename",
        "shuffle",
        "sort_number",
        "sort_title",
        "sort_length",
        "cd_information",
        "extended_information",
        "clear_metadata",
        "clear_read_crc",
        "clear_test_crc",
        "clear_both_crcs",
        "title_case",
        "lower_case",
        "split_artist",
        "swap_artist",
        "trim_spaces",
        "copy_metadata",
        "paste_metadata",
        "undo_clear",
        "new_profile",
        "save_profile",
        "load_profile",
        "delete_profile",
        "import_profile",
        "import_database",
        "browse_database",
        "batch_metadata",
        "export_text",
        "export_db_text",
        "export_csv",
        "export_library_db_text",
        "export_cdplayer",
        "export_library_cdplayer",
        "import_cdplayer",
        "get_lyrics",
        "get_metadata",
        "submit_metadata",
        "print_disc_label",
        "catalog_wav",
        "catalog_compressed",
        "range_wav",
        "range_compressed",
        "indices_wav",
        "indices_compressed",
        "copy_wav",
        "copy_compressed",
        "test_tracks",
        "test_copy_wav",
        "test_copy_compressed",
        "test_image_wav",
        "test_image_compressed",
        "image_compressed",
        "compression_queue",
        "saved_extractions",
        "image_wav",
        "cue_current",
        "cue_single",
        "cue_noncompliant",
        "cue_leftout",
        "cue_corrected",
        "detect_gaps",
        "test_gaps",
        "gaps_leave",
        "gaps_previous",
        "gaps_next",
    }
)


def command_reason(command: str, *, demonstration: bool = False) -> str:
    if command in ("detect_gaps", "test_gaps") and demonstration:
        return "Unavailable in preview: load an audio CD or virtual source."

    if (
        command
        in (
            "catalog_wav",
            "catalog_compressed",
            "range_wav",
            "range_compressed",
            "indices_wav",
            "indices_compressed",
            "copy_wav",
            "image_wav",
            "copy_compressed",
            "image_compressed",
            "test_tracks",
            "test_copy_wav",
            "test_copy_compressed",
            "test_image_wav",
            "test_image_compressed",
        )
        and demonstration
    ):
        return "Preview only: load an audio CD or virtual source to run this operation."
    if command.startswith("cue_") and demonstration:
        return "Unavailable in preview: load an audio source with a known layout."

    if command in IMPLEMENTED_COMMANDS:
        return ""

    return (
        "Not implemented: this operation has no working audio or provider backend yet."
    )


def mark_unimplemented(target: QWidget | QAction, reason: str) -> None:
    """An empty reason restores the original tooltip and normal appearance."""
    if target.property("implementationBaseTooltip") is None:
        target.setProperty("implementationBaseTooltip", target.toolTip())

    original = target.property("implementationBaseTooltip")
    target.setProperty("unimplemented", bool(reason))
    target.setProperty("implementationReason", reason)
    target.setToolTip("\n".join(part for part in (original, reason) if part))

    if isinstance(target, QWidget):
        if target.property("implementationBasePalette") is None:
            target.setProperty("implementationBasePalette", target.palette())

        refresh_marker_palette(target)
        target.setAccessibleDescription(reason)
        target.style().unpolish(target)
        target.style().polish(target)
        target.update()
    else:
        # Native macOS menus do not use QMenu's custom paint palette. Retain a
        # visible status marker without changing labels or command shortcuts.
        if target.property("implementationBaseIcon") is None:
            target.setProperty("implementationBaseIcon", target.icon())

        original_icon = target.property("implementationBaseIcon")

        if reason:
            target.setIcon(
                QApplication.style().standardIcon(
                    QStyle.StandardPixmap.SP_MessageBoxWarning
                )
            )
        elif isinstance(original_icon, QIcon):
            target.setIcon(original_icon)


class _MenuPalette(Protocol):
    # PySide6 6.12 incorrectly types public style-option fields as EllipsisType.
    palette: QPalette


class FeatureMenu(QMenu):
    """Keep ordinary QAction shortcuts/checks, while coloring incomplete entries."""

    def initStyleOption(self, option: QStyleOptionMenuItem, action: QAction) -> None:
        super().initStyleOption(option, action)

        if not action.property("unimplemented"):
            return

        typed = cast(_MenuPalette, option)
        palette = QPalette(typed.palette)

        for role in (
            QPalette.ColorRole.Text,
            QPalette.ColorRole.WindowText,
            QPalette.ColorRole.ButtonText,
        ):
            palette.setColor(role, unimplemented_color(typed.palette))

        typed.palette = palette

    def refresh_status(self) -> None:
        actions = [action for action in self.actions() if not action.isSeparator()]

        for action in actions:
            submenu = action.menu()

            if isinstance(submenu, FeatureMenu):
                submenu.refresh_status()

        incomplete = bool(actions) and all(
            action.property("unimplemented") for action in actions
        )
        mark_unimplemented(
            self.menuAction(),
            "Not implemented: all operations in this menu are pending."
            if incomplete
            else "",
        )
        self.update()
