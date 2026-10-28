"""Extraction, naming, output and general option pages.

Platform-specific Windows Autostart and ASPI controls are omitted.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QWidget,
)

from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.planning.naming import render
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.availability import mark_unimplemented

from .page import SettingsPage, enabled_by, indented


def extraction(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "extraction")
    page.check(
        "fill_missing_samples", "Fill up missing offset samples with silence", True
    )
    page.check("synchronize_tracks", "Synchronize between tracks", True)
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

    page.label("Extraction and compression priority")
    priority = page.choice("priority", ("Idle", "Normal", "High"), "Normal")
    priority.setMaximumWidth(190)
    page.content.addWidget(priority)

    page.label("Error recovery quality")
    quality = page.choice("recovery_quality", ("Low", "Medium", "High"), "Medium")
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

    page.check("alternate_playback", "Use alternate CD play routines")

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
    page.check("confirm_overwrite", "Ask before overwriting files", True)
    page.check("show_status", "Show status dialog after extraction", True)
    page.check("beep", "Beep after extraction finished")
    page.check("eject", "Eject CD after extraction finished")

    page.label("On extraction offer the possibility to")
    power, selected = page.radio_group("power_action", 0)

    for value, (key, label) in enumerate(
        (
            ("shutdown", "shut down computer"),
            ("restart", "restart computer"),
            ("hibernate", "hibernate computer"),
        )
    ):
        indented(page, page.radio(power, key, label, value, selected))

    indented(
        page, page.check("wait_for_compressors", "wait for external compressors", True)
    )

    page.row(
        "Use language within application",
        page.choice("language", ("English",), "English"),
    )
    page.check("english_logs", "Create log files always in English language", True)

    return page.finish()


def tools(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "tools")
    page.check("create_cue", "Create CUE sheet after extraction")
    page.check("cue_codes", "Retrieve UPC / ISRC codes in CUE sheet generation")
    page.check("cue_cd_text", "Use CD-Text information in CUE sheet generation", True)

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

    page.check("convert_cover", "Convert BMP image files automatically to JPG", True)

    queued = page.check(
        "queue_compressors",
        "On extraction, start external compressors queued in the background",
        True,
    )
    threads = page.number("compressor_threads", 1, 1, 4)
    page.row("Use", threads, "simultaneous external compressor thread(s)", indent=24)
    enabled_by(queued, threads)

    page.check("hide_compressor_window", "Do not open external compressor window", True)
    page.check(
        "offer_drive_submission",
        "Submit drive features after detection (but ask for permission)",
    )

    # Beginner-mode resets depend on the future core and are not silently simulated.
    beginner = page.check(
        "beginner_mode", "Activate beginner mode, disable all advanced features"
    )
    beginner.setEnabled(False)
    beginner.setToolTip(
        "Beginner-mode resets will be enabled when the core settings are connected."
    )

    return page.finish()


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


def filename(settings: Preferences, *, additional: bool = False) -> SettingsPage:
    page = SettingsPage(settings, "naming/additional" if additional else "naming")
    page.label(
        "Construction of save filenames"
        + (" (when using a secondary encoder)" if additional else "")
    )

    if not additional:
        page.row("Album folder", page.field("folder"))
        page.label(
            "Optional relative folder, for example %albumartist%/%albumtitle%. "
            "An existing album folder is never overwritten."
        )
        page.row("Image filename", page.field("image"))
        page.row("Track CUE filename", page.field("cue"))
    page.label("Naming scheme (without extension)")
    scheme = page.field("scheme", "%tracknr2% - %title%")
    page.content.addWidget(scheme)

    various = page.check("use_various_scheme", "Use various artist naming scheme")
    various_scheme = page.field("various_scheme", "%tracknr2% - %artist% - %title%")
    page.row(various_scheme, indent=24)
    enabled_by(various, various_scheme)

    if not additional:
        separate_folder = page.check(
            "use_various_folder", "Use a different folder for various artists"
        )
        various_folder = page.field("various_folder")
        page.row("Album folder", various_folder, indent=24)
        enabled_by(various, separate_folder)

        def refresh_various_folder() -> None:
            various_folder.setEnabled(
                various.isChecked() and separate_folder.isChecked()
            )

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

        try:
            name = render(
                template,
                {key.strip("%"): value for key, value in FILENAME_EXAMPLE.items()},
                NamingSettings(replace_spaces=underscores.isChecked()),
            )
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
    page = SettingsPage(settings, "replacements")
    page.label(
        "Replace the following characters in filenames by the given replacement strings"
    )

    for key, character in (
        ("quote", '"'),
        ("backslash", "\\"),
        ("slash", "/"),
        ("colon", ":"),
        ("asterisk", "*"),
        ("question", "?"),
        ("less", "<"),
        ("greater", ">"),
        ("pipe", "|"),
    ):
        field = page.field(key, "_")
        field.setMaximumWidth(100)
        row = page.row(character, field)
        row.setMaximumWidth(180)

    for index in range(1, 8):
        source = page.field(f"custom_{index}_source")
        replacement = page.field(f"custom_{index}_replacement")
        row = page.row(source, replacement)
        row.setMaximumWidth(180)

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
    page.check("cdrdao", "Use CDRDAO for writing in the EAC layout editor")

    return page.finish()


def audio_plugins(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "verification")
    page.check("online", "Look up verification results online", True)
    ctdb = page.check("ctdb", "Verify copied audio with CUETools DB", True)
    repair = page.check("ctdb_repair", "Offer CTDB repair when possible", True)
    indented(page, repair)
    enabled_by(ctdb, repair)
    page.label("AccurateRip is configured in Drive Options → Offset / Speed.")
    return page.finish()
