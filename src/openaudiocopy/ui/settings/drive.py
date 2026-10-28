"""Drive configuration pages.

Hardware detection and settings are bound by the owning dialog.
"""

from PySide6.QtWidgets import QPushButton

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.availability import mark_unimplemented

from .page import SettingsPage, enabled_by, indented


def extraction_method(settings: Preferences) -> SettingsPage:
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
    mark_unimplemented(secure, "")

    stream = page.check("accurate_stream", "Drive has 'Accurate Stream' feature", True)
    cache = page.check("audio_cache", "Drive caches audio data", True)
    c2 = page.check("c2_errors", "Drive is capable of retrieving C2 error information")

    for checkbox in (stream, cache, c2):
        indented(page, checkbox)

    enabled_by(secure, stream, cache, c2)

    paranoid = page.radio(
        group, "paranoid", "Paranoid mode (not recommended)", 1, selected
    )
    disable = page.check("disable_cache", "Disable CD-ROM drive cache")
    indented(page, disable)
    enabled_by(paranoid, disable)

    page.content.addSpacing(12)

    page.label("Synchronized modes")
    page.radio(group, "fast", "Fast mode", 2, selected)
    page.content.addSpacing(12)

    page.label("Burst modes")
    burst = page.radio(group, "burst", "Burst mode", 3, selected)
    mark_unimplemented(burst, "")

    stream.setToolTip(
        "Uncheck to align reads against accepted overlap audio in secure mode."
    )
    cache.setToolTip("Request fresh reads using the source's cache-bypass capability.")
    c2.setToolTip(
        "Exclude C2-marked frames from agreement. Requires source C2 support."
    )
    page.content.addSpacing(20)

    detect = QPushButton("Detect Read Features...")
    detect.setObjectName("detect_read_features")
    examine = QPushButton("Examine C2 Feature...")
    examine.setObjectName("examine_c2")
    page.row(detect, examine)
    return page.finish()


def drive(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "drive/read")
    page.label("Drive read command")
    command = page.choice(
        "command",
        (
            "Autodetect read command",
            "Read command MMC",
            "Read command Read10",
            "Read command Density",
            "Read command D8",
            "Read command D5",
            "Read command D4",
            "Read command MMC 1",
            "Read command MMC 2",
            "Read command MMC 3",
            "Read command MMC 4",
            "Read command D4 1",
            "Read command D4 2",
        ),
        "Autodetect read command",
    )
    page.content.addWidget(command)
    page.content.addWidget(page.backend_button("Autodetect read command now"))
    page.content.addSpacing(20)

    page.check("big_endian", '"Big Endian" byte order (Motorola)')
    page.label('This "Big Endian" byte mode is used on some drives.', indent=24)

    page.check("swap_channels", "Swap channels")
    page.label(
        "Very few drives will have exchanged stereo channels on extraction.", indent=24
    )

    page.check("spin_up", "Spin up drive before extraction")
    page.label(
        "Some drives already read data on spin up. "
        "This can cause problems on extraction.",
        indent=24,
    )

    page.check("cd_text", "CD-Text Read capable drive")

    return page.finish()


def offset(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "drive/offset")
    group, selected = page.radio_group("mode", 0)

    read_mode = page.radio(
        group, "read_offset", "Use read sample offset correction", 0, selected
    )
    read = page.number("read_samples", 0, -999999, 999999)
    page.row(read, "Read sample offset correction value", indent=24)
    detect = QPushButton("Configure drive offset...")
    detect.setObjectName("configure_offset")
    page.row(detect, indent=24)
    page.content.addSpacing(20)

    combined_mode = page.radio(
        group,
        "combined_offset",
        "Use combined read/write sample offset correction",
        1,
        selected,
    )
    combined = page.number("combined_samples", 0, -999999, 999999)
    page.row(combined, "Combined read/write sample offset correction value", indent=24)
    enabled_by(read_mode, read)

    enabled_by(combined_mode, combined)

    page.check("overread", "Overread into Lead-In and Lead-Out")
    page.content.addSpacing(20)

    page.row(
        page.choice(
            "speed",
            ("Actual", "1×", "2×", "4×", "8×", "16×", "24×", "32×", "48×"),
            "Actual",
        ),
        "Speed selection",
    )
    page.check("reduce_speed", "Allow speed reduction during extraction", True)
    page.check("accuraterip", "Use AccurateRip with this drive", True)

    return page.finish()


def gaps(settings: Preferences) -> SettingsPage:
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


def writer(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "drive/writer")
    page.row("Write samples offset", page.number("offset", 0, -999999, 999999))
    page.content.addWidget(page.backend_button("Create Offset Test CD"))
    page.content.addSpacing(20)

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
    page.content.addWidget(page.backend_button("Detect Write Features..."))

    return page.finish()
