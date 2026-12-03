"""CD-Text as the recorder writes it, and whether it fits on a disc."""

from .devices import WriteOptions
from .model import WritePlan


def uppercase_cd_text(value: str) -> str:
    """Uppercase within ISO-8859-1, the only character set CD-Text is written in.

    Unicode uppercasing leaves that set for a few letters ("ÿ" becomes "Ÿ", "µ"
    becomes Greek "Μ") or changes the length ("ß" becomes "SS"). Those letters
    keep their original form.
    """
    result = []
    for character in value:
        upper = character.upper()
        if len(upper) == 1 and ord(upper) < 256:
            result.append(upper)
        else:
            result.append(character)
    return "".join(result)


# The native writer keeps at most 253 text packs before the three size packs
# (raw_image.cpp add_text). Each pack carries 12 bytes; every value ends in a
# null byte. EAC refuses such layouts as "Too much CD-Text information".
MAX_CD_TEXT_PACKS = 253
CD_TEXT_PACK_BYTES = 12
TOO_MUCH_CD_TEXT = (
    "Too much CD-Text information!\n\n"
    "Only around 3 kBytes of CD-Text information are possible.\n\n"
    "Please reduce the CD-Text information for this layout."
)


def disc_text(
    plan: WritePlan, options: WriteOptions
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """The album and track text fields exactly as the recorder receives them."""
    project = plan.project

    def text(value: str) -> str:
        if not options.cd_text:
            return ""
        return uppercase_cd_text(value) if options.uppercase else value

    def title(value: str, artist: str) -> str:
        if options.include_artist and artist:
            value = f"{artist} - {value}"
        return text(value)

    album = {
        "title": text(project.title),
        "performer": text(project.performer),
        "composer": text(project.composer),
        "catalog": project.catalog if options.codes else "",
    }
    tracks = [
        {
            "title": title(track.metadata.title, track.metadata.performer),
            "performer": text(track.metadata.performer),
            "composer": text(track.metadata.composer),
            "isrc": track.metadata.isrc if options.codes else "",
        }
        for track in plan.tracks
    ]
    return album, tracks


def cd_text_pack_count(plan: WritePlan, options: WriteOptions) -> int:
    """The number of CD-Text text packs the native writer builds for a plan."""
    album, tracks = disc_text(plan, options)
    items = [album, *tracks]
    if not any(
        item[key] for item in items for key in ("title", "performer", "composer")
    ):
        return 0

    packs = 0
    for key in ("title", "performer", "composer", "isrc"):
        values = [
            item["catalog" if key == "isrc" and item is album else key]
            for item in items
        ]
        if any(values):
            size = sum(len(value) + 1 for value in values)
            packs += -(-size // CD_TEXT_PACK_BYTES)
    return packs


def check_cd_text_size(plan: WritePlan, options: WriteOptions) -> None:
    """Refuse a layout whose CD-Text does not fit on a disc, as EAC does."""
    if cd_text_pack_count(plan, options) > MAX_CD_TEXT_PACKS:
        raise ValueError(TOO_MUCH_CD_TEXT)
