"""Compression configuration pages.

Editing an encoder path does not execute it. Windows ACM encoders are unsupported.
"""

from openaudiocopy.preferences import Preferences

from .page import SettingsPage, enabled_by, indented


def waveform(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "waveform")
    page.label("Wave format")
    page.content.addWidget(page.choice("format", ("Microsoft PCM",), "Microsoft PCM"))
    page.content.addSpacing(20)

    page.label("Sample format")
    page.content.addWidget(
        page.choice(
            "sample_format",
            ("44.100 kHz; 16 Bit; Stereo",),
            "44.100 kHz; 16 Bit; Stereo",
        )
    )
    page.content.addSpacing(20)

    page.check("id3", "Add ID3 tag")
    page.label("Encoding quality")
    quality, selected = page.radio_group("quality", 0)
    page.radio(quality, "high_quality", "High quality (slow)", 0, selected)
    page.radio(quality, "low_quality", "Low quality (fast)", 1, selected)
    page.content.addSpacing(20)

    headerless = page.check("headerless", "Do not write WAV header to file")
    extension = page.field("extension", ".wav")
    page.row("File extension for headerless files", extension, indent=24)
    enabled_by(headerless, extension)

    return page.finish()


def comment(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "tags/comment")
    page.check(
        "lame_decoder", "Use LAME command line encoder/decoder for decoding MP3 files"
    )
    page.content.addSpacing(30)

    page.label("Construction of the ID3 Tag comment field on extraction")
    group, selected = page.radio_group("mode", 0)

    for value, (key, label) in enumerate(
        (
            ("main_comment", "Write the comment text specified on the main screen"),
            ("track_number", 'Write "Track <tracknumber>" into ID3 Tag comment field'),
            ("crc", "Write CRC checksum into ID3 Tag comment field"),
            ("freedb", "Write freedb ID into ID3 Tag comment field"),
        )
    ):
        page.radio(group, key, label, value, selected)

    custom = page.radio(
        group,
        "custom_comment",
        "Write following text into ID3 Tag comment field",
        4,
        selected,
    )
    text = page.field("text")
    page.row(text, indent=24)
    enabled_by(custom, text)

    return page.finish()


def tags(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "tags")
    v1 = page.check("v1", "Write ID3 V1 tags", True)
    v11 = page.check("v11", "Use ID3 V1.1 tags instead of ID3 V1.0 tags", True)
    indented(page, v11)
    page.content.addSpacing(12)

    v2 = page.check("v2", "Write ID3 V2 tags, using a padding of", True)
    padding = page.number("padding_kb", 4, 0, 1024)
    page.row(padding, "kB", indent=24)
    v24 = page.check("v24", "Use ID3V2.4.0 tags instead of ID3V2.3.0 tags")
    track = page.check(
        "track_total", "Use track format xx/xx in ID3V2 tags (e.g. 01/16)", True
    )
    unsync = page.check(
        "unsynchronization", "Use unsynchronization scheme on ID3V2 tags"
    )
    utf16 = page.check("utf16", "Write ID3V2 tags using UTF16", True)
    cover = page.check("embed_cover", "Add cover image to ID3V2 tag", True)

    for control in (v24, track, unsync, utf16, cover):
        indented(page, control)

    enabled_by(v1, v11)

    enabled_by(v2, padding, v24, track, unsync, utf16, cover)

    page.content.addSpacing(12)

    folder = page.check("cover_file", "Write cover image into extraction folder")
    name = page.field("cover_name", "folder")
    page.row("Naming scheme:", name, indent=24)
    enabled_by(folder, name)

    return page.finish()
