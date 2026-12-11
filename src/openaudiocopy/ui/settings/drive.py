"""Drive configuration pages.

Hardware detection and settings are bound by the owning dialog.
"""

from PySide6.QtWidgets import QComboBox, QPushButton, QSpinBox

from openaudiocopy.core.models.drive_speed import CD_RATE_KBPS
from openaudiocopy.core.models.read_command import ReadCommand
from openaudiocopy.preferences.model import SettingsSource
from openaudiocopy.preferences.reading import AUTOMATIC_SPEED, CURRENT_SPEED
from openaudiocopy.ui.drive_speeds import speed_label, speed_multiple

from .page import SettingsPage, enabled_by, indented

# Indent of a setting's explanation under it.
INDENT = 24

# Requests offered until the drive's own rates are known. A drive answers a
# rate it does not have with the next one at or above it.
NOMINAL_SPEEDS = tuple(
    CD_RATE_KBPS * multiple for multiple in (1, 2, 4, 8, 16, 24, 32, 48)
)


def speed_options(
    selected: int, selectable: tuple[int, ...] | None
) -> list[tuple[str, int]]:
    """Current and Automatic, then the drive's rates or the nominal requests,
    lowest first. Current, as in EAC, leaves the drive's speed alone.

    A saved request stays in the list when the drive does not offer it, so
    that opening the dialog never changes it.
    """
    options = [("Current", CURRENT_SPEED), ("Automatic", AUTOMATIC_SPEED)]
    offered = NOMINAL_SPEEDS if selectable is None else selectable
    rates = set(offered)
    if selected > 0:
        rates.add(selected)

    for rate in sorted(rates):
        label = speed_multiple(rate)
        if selectable is not None:
            label = speed_label(rate)
        if rate not in offered:
            label += ", not offered by this drive"
        options.append((label, rate))

    return options


def show_selectable_speeds(page: SettingsPage, selectable: tuple[int, ...]) -> None:
    """List the rates the drive's feature detection found it can be set to."""
    control = page.controls["speed_kbps"]
    assert isinstance(control, QComboBox)
    selected = control.currentData()

    control.clear()
    for label, rate in speed_options(selected, selectable):
        control.addItem(label, rate)
    control.setCurrentIndex(control.findData(selected))
    control.setToolTip("The speeds this drive reported in Detect Read Features.")


def extraction_method(settings: SettingsSource) -> SettingsPage:
    """EAC's Extraction Method page: its four read modes under its headings."""
    page = SettingsPage(settings, "drive/extraction")
    group, selected = page.radio_group("mode", 3)

    page.label("Secure modes")
    secure = page.radio(
        group,
        "secure",
        "Secure mode with following drive features (recommended)",
        0,
        selected,
    )
    secure.setToolTip(
        "If one of these secure modes is selected, the extracted audio is "
        "checked for correctness and if errors occur, EAC will try to recover "
        "them. It is important that the correct settings are used below."
    )
    stream = page.check("accurate_stream", "Drive has 'Accurate Stream' feature", True)
    cache = page.check("audio_cache", "Drive caches audio data", True)
    c2 = page.check("c2_errors", "Drive is capable of retrieving C2 error information")
    for checkbox in (stream, cache, c2):
        indented(page, checkbox)

    paranoid = page.radio(
        group, "paranoid", "Paranoid mode (not recommended)", 1, selected
    )
    paranoid.setToolTip(
        "This is the oldest secure mode of EAC. It reads and rereads the "
        "sectors in smaller blocks. This decreases performance, so this mode "
        "is not recommended."
    )
    disable_cache = page.check("disable_cache", "Disable CD-ROM drive cache")
    disable_cache.setToolTip(
        "The cache of the drive will be disabled, but beware because this "
        "option could produce some strange noises with some drives."
    )
    indented(page, disable_cache)
    enabled_by(paranoid, disable_cache)

    page.content.addSpacing(12)
    page.label("Synchronized modes")
    fast = page.radio(group, "fast", "Fast mode", 2, selected)
    fast.setToolTip(
        "Fast mode is a standard synchronized extraction mode, called "
        "'normal', 'synchronized' or 'jitter-corrected' mode in other "
        "programs. This non-secure mode should be used if your drive does not "
        "support accurate stream."
    )

    page.content.addSpacing(12)
    page.label("Burst modes")
    burst = page.radio(group, "burst", "Burst mode", 3, selected)
    burst.setToolTip(
        "Burst mode is the fastest mode available. The audio data is read "
        "without any error correction."
    )

    stream.setToolTip(
        "Uncheck when the drive's reads do not start exactly where they are "
        "asked to: each read is then lined up with the audio before it."
    )
    cache.setToolTip("Request fresh reads using the source's cache-bypass capability.")
    c2.setToolTip(
        "Exclude C2-marked frames from agreement. Requires source C2 support."
    )
    page.content.addSpacing(20)

    detect = QPushButton("Detect Read Features...")
    detect.setObjectName("detect_read_features")
    examine = QPushButton("Examine C2 Feature...")
    examine.setObjectName("examine_c2_feature")
    examine.setToolTip(
        "Scan a damaged CD for a place where the drive reports a C2 error."
    )
    page.row(detect, examine)
    return page.finish()


def drive(settings: SettingsSource) -> SettingsPage:
    page = SettingsPage(settings, "drive/read")

    page.label("Drive read command")
    command = page.choice(
        "command",
        [choice.label for choice in ReadCommand],
        ReadCommand.AUTODETECT.value,
    )
    command.setObjectName("read_command")
    autodetect = QPushButton("Autodetect read command now")
    autodetect.setObjectName("autodetect_read_command")
    autodetect.setToolTip("Try each read command on the audio CD in this drive.")
    page.row(command, autodetect)
    page.label(
        "Drives made since the late 1990s read with MMC. The other commands are "
        "for older drives, and a wrong one can return silence or stop the drive.",
        indent=INDENT,
    )
    page.check("vendor_commands", "Allow vendor read commands (D4, D5, D8)")
    page.label(
        "Autodetect and Detect Read Features try them last. On Linux they need "
        "administrator rights, and OpenAudioCopy asks for the password the first "
        "time it sends one.",
        indent=INDENT,
    )

    page.check("big_endian", "Big Endian")
    page.label(
        "For drives that return each sample with its two bytes swapped.",
        indent=INDENT,
    )
    page.check("swap_channels", "Swap channels")
    page.label(
        "For drives that return the right channel before the left.",
        indent=INDENT,
    )
    page.check("spin_up", "Spin up drive before extraction")
    page.check("cd_text", "CD-Text Read capable drive")
    page.label(
        "Clear it for a drive that hangs or fails when asked for CD-Text.",
        indent=INDENT,
    )

    return page.finish()


def offset(settings: SettingsSource) -> SettingsPage:
    page = SettingsPage(settings, "drive/offset")
    group, selected = page.radio_group("mode", 0)

    read_mode = page.radio(
        group, "read_offset", "Use read sample offset correction", 0, selected
    )
    read = page.number("read_samples", 0, -999999, 999999)
    read_row = page.row(read, "Read sample offset correction value", indent=24)
    # EAC's detection, beside OAC's configuration of the offset.
    detect = QPushButton("Detect read sample offset correction...")
    detect.setObjectName("detect_offset")
    configure = QPushButton("Configure drive offset...")
    configure.setObjectName("configure_offset")
    buttons = page.row(detect, configure, indent=24)
    space = page.spacer(20)

    combined_mode = page.radio(
        group,
        "combined_offset",
        "Use combined read/write sample offset correction",
        1,
        selected,
    )
    combined = page.number("combined_samples", 0, -999999, 999999)
    combined_row = page.row(
        combined, "Combined read/write sample offset correction value", indent=24
    )
    enabled_by(read_mode, read)

    enabled_by(combined_mode, combined)

    overread = page.check("overread", "Overread into Lead-In and Lead-Out")
    overread_space = page.spacer(20)
    # Beginner mode keeps the read offset and resets the rest.
    page.advanced(
        read_mode,
        read_row,
        buttons,
        space,
        combined_mode,
        combined_row,
        overread,
        overread_space,
    )

    saved_speed = settings.get("drive/offset/speed_kbps")
    assert type(saved_speed) is int
    page.row(
        page.valued_choice("speed_kbps", speed_options(saved_speed, None)),
        "Speed selection",
    )
    page.check("reduce_speed", "Allow speed reduction during extraction", True)
    page.check("accuraterip", "Use AccurateRip with this drive", True)

    return page.finish()


def gaps(settings: SettingsSource) -> SettingsPage:
    page = SettingsPage(settings, "drive/gaps")
    page.form(
        (
            "Gap/Index retrieval method:",
            page.choice(
                "method",
                (
                    "Automatic",
                    "Detection method A",
                    "Detection method B",
                    "Detection method C",
                ),
                "Automatic",
            ),
        ),
        (
            "Detection accuracy:",
            page.choice("accuracy", ("Inaccurate", "Accurate", "Secure"), "Accurate"),
        ),
    )
    page.label(
        "Automatic tries the available methods. "
        "Secure checks repeated measurements for agreement."
    )
    return page.finish()


def writer(settings: SettingsSource) -> SettingsPage:
    page = SettingsPage(settings, "drive/writer")
    # Not a preference: the dialog fills and saves it for the selected drive.
    offset = QSpinBox()
    offset.setObjectName("writer_offset")
    offset.setRange(-999999, 999999)
    offset.setMaximumWidth(100)
    # As in EAC, the test CD is written with the offset beside it.
    create = QPushButton("Create Offset Test CD")
    create.setObjectName("create_offset_test_cd")
    create.setEnabled(False)
    create.setToolTip(
        "Writes an offset test CD with this write offset; the CD is filled with "
        "noise. Written with 0, it gives the combined read/write offset of this "
        "writer and a reader through Detect read sample offset correction. "
        "Written with the correct write offset, it gives any reader's own "
        "read offset."
    )
    offset_row = page.row(offset, "Write samples offset", create)
    space = page.spacer(20)
    # Turning beginner mode on sets the write offset to 0.
    page.advanced(offset_row, space)

    page.label("After burning finished")
    group, selected = page.radio_group("eject_mode", 1)

    for value, (key, label) in enumerate(
        (
            ("reload", "reset drive by ejecting and loading CD-R"),
            ("eject", "only eject CD-R"),
            ("keep_loaded", "do not eject CD-R"),
        )
    ):
        indented(page, page.radio(group, key, label, value, selected))

    page.content.addSpacing(20)

    page.check("write_codes", "Drive is able to write UPC/ISRC")
    page.check("write_cd_text", "Drive is able to write CD-Text")
    detect = QPushButton("Detect Write Features…")
    detect.setObjectName("writer_features")
    detect.setEnabled(False)
    page.content.addWidget(detect)

    return page.finish()
