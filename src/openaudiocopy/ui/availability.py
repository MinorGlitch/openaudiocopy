"""Visible implementation status, independent of temporary enabled/disabled state.

Only commands with working behavior belong in IMPLEMENTED_COMMANDS. Remove a
setting's marker when the engine actually consumes it, not just when it saves.
"""

from typing import Protocol, cast

from PySide6.QtGui import QAction, QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication, QMenu, QStyle, QStyleOptionMenuItem, QWidget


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


SETTINGS_PENDING = "Not implemented: saved preferences do not affect extraction yet."
PREVIEW_ONLY = "Preview only: no audio is processed or verified."

IMPLEMENTED_SETTINGS = frozenset(
    {
        "naming/scheme",
        "naming/various_scheme",
        "naming/use_various_scheme",
        "naming/replace_spaces",
        "naming/folder",
        "naming/various_folder",
        "naming/use_various_folder",
        "naming/image",
        "naming/cue",
        "metadata/musicbrainz/contact",
        "metadata/provider/name",
        "metadata/musicbrainz/offline",
        "general/theme",
        "general/appearance",
        "directories/path",
        "directories/mode",
        "drive/extraction/accurate_stream",
        "drive/extraction/audio_cache",
        "drive/extraction/c2_errors",
        "drive/gaps/method",
        "drive/gaps/accuracy",
        "extraction/recovery_quality",
        "drive/offset/read_samples",
        "drive/offset/combined_samples",
        "drive/offset/accuraterip",
        "general/show_status",
        "general/display_frames",
        "tools/create_cue",
        "tools/cue_codes",
        "tools/cue_cd_text",
        "tools/write_report",
        "tools/report_checksum",
        "tools/eac_log_compatibility",
        "tools/private_report_paths",
        "verification/online",
        "verification/ctdb",
        "verification/ctdb_repair",
        "extraction/fill_missing_samples",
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
    }
)

IMPLEMENTED_COMMANDS = frozenset(
    {
        "get_cdtext",
        "compare_wavs",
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
        "empty_disc",
        "about",
        "help",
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
        "new_profile",
        "save_profile",
        "load_profile",
        "delete_profile",
        "import_profile",
        "import_database",
        "browse_database",
        "get_metadata",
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
        "image_wav",
        "cue_current",
        "cue_single",
        "cue_noncompliant",
        "cue_leftout",
        "cue_corrected",
        "detect_gaps",
        "test_gaps",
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

    if command.startswith("settings_") or command == "wizard":
        return SETTINGS_PENDING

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
