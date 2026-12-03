"""Compression Options → ID3 Tag and Comment, as in EAC.

The ID3 Tag page has EAC's options, with the ID3v2 version and text encoding
as choices instead of EAC's two boxes, so ID3v2.2 and UTF-8 can be chosen too.
"""

from openaudiocopy.preferences import Preferences

from .page import SettingsPage, enabled_by, indented


def id3_tag(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "id3")

    v1 = page.check("v1", "Write ID3 V1 tags")
    v1_1 = page.check("v1_1", "Use ID3 V1.1 tags instead of ID3 V1.0 tags")
    v1_1.setToolTip("V1.1 keeps the track number in the last two bytes of the comment.")
    indented(page, v1_1)
    enabled_by(v1, v1_1)
    page.content.addSpacing(12)

    v2 = page.check("v2", "Write ID3 V2 tags, using a padding of")
    padding = page.number("padding_kb", 0, 0, 1024)
    padding.setToolTip(
        "Room left in the tag for later edits, so changing a tag does not "
        "rewrite the whole file."
    )
    page.content.removeWidget(v2)
    page.row(v2, padding, "kB")

    version = page.choice("version", ("ID3v2.2", "ID3v2.3", "ID3v2.4"), "2.3")
    version.setToolTip(
        "ID3v2.3 is read by nearly every player, Windows included. ID3v2.4 "
        "keeps repeated values apart and allows UTF-8; ID3v2.2 is for old "
        "players only."
    )
    text = page.choice(
        "text",
        ("Latin-1, or UTF-16 where needed", "UTF-16", "UTF-8 (ID3v2.4)"),
        "utf-16",
    )
    text.setToolTip(
        "Latin-1 holds Western European characters only; a field that needs "
        "more is written as UTF-16, so nothing is lost. UTF-8 needs ID3v2.4; "
        "with another version such fields use UTF-16."
    )
    repeated = page.choice("repeated", ("Keep apart", "Join with /"), "separate")
    repeated.setToolTip(
        "ID3v2.2 and v2.3 have no standard for repeated values, such as two "
        "artists. Kept apart, OpenAudioCopy and many taggers read each value; "
        "some players, Windows among them, show only the first. Joined with /, "
        "every player shows them as one text. ID3v2.4 always keeps them apart."
    )
    page.row("ID3V2 version", version, indent=24)
    page.row("Text encoding", text, indent=24)
    page.row("Repeated values in ID3v2.2/2.3", repeated, indent=24)
    track_total = page.check(
        "track_total", "Use track format xx/xx in ID3V2 tags (e.g. 01/16)"
    )
    unsync = page.check(
        "unsynchronisation", "Use unsyncronization scheme on ID3V2 tags"
    )
    unsync.setToolTip(
        "Correct by the standard, but many players, Windows Media Player "
        "among them, then cannot read the tags."
    )
    cover = page.check("cover", "Add cover image to ID3V2 tag")
    cover.setToolTip(
        "Together with each preset's Embed cover artwork. For a command-line "
        "encoder it gives %hascover% and %coverfile%."
    )
    for control in (track_total, unsync, cover):
        indented(page, control)
    enabled_by(v2, padding, version, text, repeated, track_total, unsync, cover)
    page.content.addSpacing(12)

    folder = page.check("cover_to_folder", "Write cover image into extraction folder")
    name = page.field("cover_name")
    name.setToolTip(
        "The cover file's name, with album fields such as %albumtitle% or a "
        "fixed name; .jpg, .png or the image's own type is added."
    )
    page.row("Naming scheme:", name, indent=24)
    enabled_by(folder, name)
    return page.finish()


def comment(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "comment")
    page.label("Construction of the ID3 Tag comment field on extraction")
    group, selected = page.radio_group("mode", 0)
    radios = [
        page.radio(group, key, label, value, selected)
        for value, (key, label) in enumerate(
            (
                ("cd_comment", "Use the comment of the main screen"),
                ("track_number", 'Use "Track <tracknumber>"'),
                ("crc", "Use the CRC checksum"),
                ("freedb_id", "Use the freedb ID"),
                ("use_text", "Use the following text"),
            )
        )
    ]
    for radio in radios:
        indented(page, radio)
    text = page.field("text")
    page.row(text, indent=48)
    enabled_by(radios[-1], text)
    page.label(
        "OpenAudioCopy uses this comment for every file it extracts, in any "
        "format, and for the command line's %comment%.",
    )
    return page.finish()
