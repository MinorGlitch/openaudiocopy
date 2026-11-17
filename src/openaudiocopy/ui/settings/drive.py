"""Drive configuration pages.

Hardware detection and settings are bound by the owning dialog.
"""

from PySide6.QtWidgets import QPushButton

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.availability import mark_unimplemented

from .page import SettingsPage, enabled_by, indented


def extraction_method(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "drive/extraction")
    group, selected = page.radio_group("mode", 1)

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

    page.content.addSpacing(12)
    burst = page.radio(group, "burst", "Burst mode", 1, selected)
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
    page.check("spin_up", "Spin up drive before extraction")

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
            ("Automatic", "1×", "2×", "4×", "8×", "16×", "24×", "32×", "48×"),
            "actual",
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
    calibrate = QPushButton("Create / Measure Offset Test CD…")
    calibrate.setObjectName("writer_calibration")
    calibrate.setEnabled(False)
    page.content.addWidget(calibrate)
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

    page.check("write_codes", "Write UPC/ISRC")
    page.check("write_cd_text", "Write CD-Text")
    detect = QPushButton("Detect Write Features…")
    detect.setObjectName("writer_features")
    detect.setEnabled(False)
    page.content.addWidget(detect)

    return page.finish()
