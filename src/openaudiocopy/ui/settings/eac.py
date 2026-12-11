"""Extraction, naming, output and general option pages.

Platform-specific Windows Autostart and ASPI controls are omitted.
"""

from pathlib import PurePath

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QWidget,
)

from openaudiocopy.application.power import can_hibernate
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.planning.naming import render, split_scheme
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.naming import (
    CUSTOM_REPLACEMENTS,
    REPLACED_CHARACTERS,
    character_replacements,
)
from openaudiocopy.ui.availability import mark_unimplemented

from .page import SettingsPage, enabled_by, indented


def extraction(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "extraction")
    fill = page.check(
        "fill_missing_samples", "Fill up missing offset samples with silence", True
    )
    synchronize = page.check("sync_track_junctions", "Synchronize between tracks", True)
    synchronize.setToolTip(
        "At track junctions OpenAudioCopy lines up the first read of a track "
        "with the end of the track before it, so that no pops or gaps occur "
        "there. This works only when adjacent tracks are extracted."
    )
    # Beginner mode keeps both on.
    page.advanced(fill, synchronize)
    page.check("trim_silence", "Delete leading and trailing silent blocks")
    page.check("skip_errors", "Skip track extraction on read or sync errors")

    skip = page.check(
        "limit_duration", "Skip track extraction after duration longer than"
    )
    duration = page.number("duration_multiplier", 5, 1, 999)
    page.content.removeWidget(skip)
    page.row(skip, duration, "times realtime")
    enabled_by(skip, duration)

    cooling = page.check("cool_drive", "After each")
    interval = page.number("cool_interval", 60, 1, 999)
    pause = page.number("cool_duration", 15, 1, 999)
    page.content.removeWidget(cooling)
    page.row(cooling, interval, "mins of extraction, cool down the drive for")
    page.row(pause, "mins", indent=24)
    enabled_by(cooling, interval, pause)

    page.check("lock_tray", "Lock drive tray during extraction", True)
    page.content.addSpacing(12)

    page.label("Error recovery quality")
    quality = page.choice(
        "recovery_quality", ("Low", "Medium", "High", "Extended"), "Medium"
    )
    quality.setMaximumWidth(190)
    page.row(
        quality,
        "A higher error recovery quality will slow down extraction "
        "on read and sync errors.",
    )

    return page.finish()


def general(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "general")

    appearance = QGroupBox("Appearance")
    form = QFormLayout(appearance)
    form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.addRow(
        "Theme", page.choice("theme", ("System native", "OpenAudioCopy"), "native")
    )
    form.addRow(
        "Color mode",
        page.choice("appearance", ("Auto (follow system)", "Light", "Dark"), "auto"),
    )
    page.content.addWidget(appearance)

    unknown = page.check("handle_unknown_cd", "On unknown CDs,", True)
    actions, selected = page.radio_group("unknown_cd_action", 0)
    query = page.radio(
        actions,
        "query_unknown_cd",
        "automatically access online metadata database",
        0,
        selected,
    )
    information = page.radio(
        actions,
        "edit_unknown_cd",
        "open CD information dialog",
        1,
        selected,
    )
    indented(page, query)
    indented(page, information)
    enabled_by(unknown, query, information)

    frames = page.check("display_frames", "Display times using frames")
    frames.setToolTip(
        "Use CD frames (75 per second) instead of hundredths for pregap lengths "
        "in extraction reports."
    )
    # Beginner mode keeps it on.
    page.advanced(frames)
    page.check("show_status", "Show status dialog after extraction", True)
    page.check("beep", "Beep after extraction finished")
    page.check("eject", "Eject CD after extraction finished")
    page.check("ask_overwrite", "Ask before overwriting files")

    offer = page.check("offer_power_action", "On extraction offer the possibility to")
    powers, power = page.radio_group("power_action", 0)
    choices = [
        page.radio(powers, "shutdown", "shut down the computer", 0, power),
        page.radio(powers, "restart", "restart the computer", 1, power),
        page.radio(powers, "hibernate", "hibernate the computer", 2, power),
    ]
    if not can_hibernate():
        choices[2].setEnabled(False)
        choices[2].setToolTip("This system cannot be hibernated by OpenAudioCopy.")
    for choice in choices:
        indented(page, choice)
    enabled_by(offer, *choices[: 3 if can_hibernate() else 2])

    return page.finish()


def tools(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "tools")
    page.check("create_cue", "Create CUE sheet after extraction")
    page.check("cue_codes", "Retrieve UPC / ISRC codes in CUE sheet generation")
    page.check("cue_cd_text", "Use CD-Text information in CUE sheet generation", True)
    encoding = page.choice(
        "cue_encoding",
        ("UTF-8", "UTF-8 with BOM", "ANSI, as EAC writes it"),
        "utf-8",
    )
    encoding.setToolTip(
        "ANSI uses the Windows code page of the system, or Windows-1252 on "
        "other systems. Characters it cannot represent are replaced with '.'."
    )
    page.row("CUE sheet text encoding:", encoding)

    playlist = page.check("playlist", "Create '.m3u' playlist on extraction")
    extended = page.check(
        "playlist_extended", "Write m3u playlist with extended information", True
    )
    utf8 = page.check("playlist_utf8", "Write m3u playlist as UTF8 file", True)
    indented(page, extended)
    indented(page, utf8)
    enabled_by(playlist, extended, utf8)

    page.check(
        "write_report", "Automatically write status report after extraction", True
    )
    checksum = page.check("report_checksum", "Append checksum to status report", True)
    indented(page, checksum)

    compatibility = page.check("eac_log_compatibility", "EAC log compatibility mode")
    compatibility.setToolTip(
        "Use EAC 1.8 headers for log checkers that do not recognize OpenAudioCopy. "
        "Audio results are unchanged. The accompanying report data identifies "
        "OpenAudioCopy as the writer. Applies to new extractions."
    )

    private_paths = page.check(
        "private_report_paths", "Hide personal file paths in logs and reports", True
    )
    private_paths.setToolTip(
        "Use paths relative to the output folder and hide external folders. "
        "Applies to automatic reports and Save Log. Uncheck to include full paths. "
        "Filenames and album metadata are kept."
    )

    page.content.addSpacing(12)
    beginner = page.check(
        "beginner_mode", "Activate beginner mode, disable all advanced features"
    )
    beginner.setToolTip(
        "Hides advanced commands, option pages and options. Turning it on sets "
        "the hidden options to the values a beginner needs and sets every "
        "drive's write offset to 0."
    )
    beginner.toggled.connect(lambda checked: confirm_beginner(page, beginner, checked))

    return page.finish()


def confirm_beginner(page: SettingsPage, control: QCheckBox, checked: bool) -> None:
    """Ask before beginner mode is turned on, as EAC does; No clears the box."""
    if not checked or page.beginner:
        return

    answer = QMessageBox.question(
        page,
        "OAC Options",
        "Setting the beginner mode will reset some other options to their "
        "default values. Do you want to continue?",
    )
    if answer != QMessageBox.StandardButton.Yes:
        control.setChecked(False)


def normalize(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "normalization")
    toggle = page.check("enabled", "Normalize")
    page.content.addSpacing(24)

    target = page.percentage("target", 98)
    page.row("Normalize to", target)
    page.content.addSpacing(24)

    page.label("But only if Peak Level is")
    low = page.percentage("lower_threshold", 85)
    high = page.percentage("upper_threshold", 99)
    page.row("smaller than", low)
    page.label("or")
    page.row("greater than", high)

    enabled_by(toggle, target, low, high)

    page.indent_after(toggle)

    return page.finish()


FILENAME_TOKENS = (
    ("%title%", "Track title"),
    ("%artist%", "Track artist"),
    ("%composer%", "Track composer"),
    ("%tracknr1%", "Track number (at least 1 digit)"),
    ("%tracknr2%", "Track number (at least 2 digits)"),
    ("%tracknr3%", "Track number (at least 3 digits)"),
    ("%lengthmin%", "Track duration (minutes part)"),
    ("%lengthsec%", "Track duration (seconds part)"),
    ("%year%", "Release year"),
    ("%albumtitle%", "CD title"),
    ("%albumartist%", "CD artist"),
    ("%albumcomposer%", "CD composer"),
    ("%albuminterpret%", "CD interpret"),
    ("%comment%", "CD comment"),
    ("%totalcds%", "Number of CDs in a set"),
    ("%cdnumber%", "Number of the CD within a set"),
    ("%numtracks%", "Total number of tracks on the CD"),
    ("%genre%", "ID3 music type"),
    ("%cddbtype%", "CDDB music type"),
    ("%cddbid%", "freedb ID"),
)


FILENAME_EXAMPLE = {
    "%title%": "Dancing Queen",
    "%artist%": "ABBA",
    "%composer%": "B. Andersson",
    "%tracknr1%": "3",
    "%tracknr2%": "03",
    "%tracknr3%": "003",
    "%lengthmin%": "03",
    "%lengthsec%": "51",
    "%year%": "2006",
    "%albumtitle%": "Number Ones",
    "%albumartist%": "ABBA",
    "%albumcomposer%": "B. Andersson",
    "%albuminterpret%": "ABBA",
    "%comment%": "Preview",
    "%totalcds%": "1",
    "%cdnumber%": "1",
    "%numtracks%": "18",
    "%genre%": "Pop",
    "%cddbtype%": "rock",
    "%cddbid%": "00000000",
}


def filename(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "naming")
    page.row("Album folder", page.field("folder"))
    page.row("Image filename", page.field("image"))
    page.row("Track CUE filename", page.field("cue"))
    page.label("Naming scheme (without extension)")
    scheme = page.field("scheme", "%tracknr2% %title%")
    page.content.addWidget(scheme)

    various = page.check("use_various_scheme", "Use various artist naming scheme")
    various_scheme = page.field("various_scheme", "%tracknr2% - %artist% - %title%")
    page.row(various_scheme, indent=24)
    enabled_by(various, various_scheme)

    separate_folder = page.check(
        "use_various_folder", "Use a different folder for various artists"
    )
    various_folder = page.field("various_folder")
    page.row("Various artists folder", various_folder, indent=24)
    enabled_by(various, separate_folder)

    def refresh_various_folder() -> None:
        various_folder.setEnabled(various.isChecked() and separate_folder.isChecked())

    various.toggled.connect(refresh_various_folder)
    separate_folder.toggled.connect(refresh_various_folder)
    refresh_various_folder()

    tokens = QWidget()
    grid = QFormLayout(tokens)
    grid.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    grid.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    grid.setContentsMargins(0, 4, 0, 4)
    grid.setVerticalSpacing(1)

    for token, description in FILENAME_TOKENS:
        grid.addRow(token, QLabel("- " + description))

    page.content.addWidget(tokens)

    example = QLineEdit("03 - Dancing Queen")
    example.setReadOnly(True)
    example.setObjectName("filename_example")
    example.setToolTip("Preview uses demonstration metadata; no files are created.")
    page.row("For example:", example)
    underscores = page.check("replace_spaces", "Replace spaces by underscores")

    def update_preview() -> None:
        template = various_scheme.text() if various.isChecked() else scheme.text()
        values = {key.strip("%"): value for key, value in FILENAME_EXAMPLE.items()}
        naming = NamingSettings(
            replace_spaces=underscores.isChecked(),
            replacements=character_replacements(settings),
        )
        # A backslash in the scheme starts a folder, as in EAC.
        folder, track = split_scheme(template)
        parts = [*folder.split("/"), track] if folder else [track]

        try:
            name = str(PurePath(*(render(part, values, naming) for part in parts)))
        except ValueError as error:
            name = str(error)
        example.setText(name)

    scheme.textChanged.connect(update_preview)
    various_scheme.textChanged.connect(update_preview)
    various.toggled.connect(update_preview)
    underscores.toggled.connect(update_preview)
    update_preview()

    return page.finish()


def replacements(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "naming/replace")
    page.label(
        "Replace the following characters in filenames by the given replacement strings"
    )

    table = QWidget()
    grid = QGridLayout(table)
    grid.setContentsMargins(0, 4, 0, 4)
    grid.setColumnStretch(2, 1)
    for row, (character, name) in enumerate(REPLACED_CHARACTERS):
        shown = QLabel(character)
        shown.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text = page.field(name)
        text.setMaxLength(32)
        grid.addWidget(shown, row, 0)
        grid.addWidget(QLabel("by"), row, 1)
        grid.addWidget(text, row, 2)

    # The user's own replacements: any other character and its text.
    first = len(REPLACED_CHARACTERS)
    for slot in range(1, CUSTOM_REPLACEMENTS + 1):
        character = page.field(f"custom{slot}_character")
        character.setMaxLength(1)
        character.setMaximumWidth(36)
        character.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text = page.field(f"custom{slot}_text")
        text.setMaxLength(32)
        grid.addWidget(character, first + slot, 0)
        grid.addWidget(QLabel("by"), first + slot, 1)
        grid.addWidget(text, first + slot, 2)
    grid.setRowMinimumHeight(first, 8)
    page.content.addWidget(table)

    page.label(
        'e.g. "AC/DC" becomes "AC,DC". Album and track information is changed '
        "this way wherever it becomes part of a file or folder name."
    )
    return page.finish()


def catalog(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "catalog")

    for key, default, label in (
        ("length", 15, "Catalog file length (in seconds)"),
        ("start", 60, "Catalog start position in a track (in seconds)"),
        ("fade_in", 2, "Fade in length (in seconds)"),
        ("fade_out", 2, "Fade out length (in seconds)"),
    ):
        field = page.number(key, default)
        field.setMaximumWidth(100)
        page.row(field, label)

    return page.finish()


def directories(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "directories")
    page.label("Standard directory for extraction")
    group, selected = page.radio_group("mode", 0)

    ask = page.radio(
        group,
        "ask_directory",
        "Ask every time (default showing last used directory)",
        0,
        selected,
    )

    specified = page.radio(group, "use_directory", "Use this directory", 1, selected)
    for radio in (ask, specified):
        mark_unimplemented(radio, "")

    path = page.directory("path")
    browse = page.browse(path, directory=True)
    page.row(path, browse, indent=24)
    enabled_by(specified, path, browse)

    return page.finish()


def write(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "write")
    page.label("CD-Text options")
    page.check("uppercase", "Upper all characters (on writing)")
    page.label('e.g. "Queen" becomes "QUEEN"', indent=24)

    page.check(
        "include_artist", "Include artist in the CD-Text track title entry (on writing)"
    )
    page.label(
        'e.g. "Bohemian Rhapsody" becomes "Queen - Bohemian Rhapsody"', indent=24
    )
    page.content.addSpacing(20)

    page.check(
        "disable_copy_flag",
        "Disable copy protection flag on adding audio files "
        "to the layout editor as default",
        True,
    )

    return page.finish()


def audio_plugins(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "verification")
    page.check("online", "Look up verification results online", True)
    ctdb = page.check("ctdb", "Verify copied audio with CUETools DB", True)
    repair = page.check("ctdb_repair", "Offer CTDB repair when possible", True)
    submit = page.check("ctdb_submit", "Submit whole-disc rips to CUETools DB", False)
    submit.setToolTip(
        "After a rip of every audio track, send its checksums, the drive model "
        "and the album title to CUETools DB, as EAC's CTDB plugin does"
    )
    review = page.check(
        "ctdb_submit_review", "Show what will be sent before sending", False
    )
    for box in (repair, submit):
        indented(page, box)
        enabled_by(ctdb, box)
    indented(page, review, 48)

    def update_review() -> None:
        review.setEnabled(ctdb.isChecked() and submit.isChecked())

    ctdb.toggled.connect(update_review)
    submit.toggled.connect(update_review)
    update_review()
    page.label("AccurateRip is configured in Drive Options → Offset / Speed.")
    return page.finish()
