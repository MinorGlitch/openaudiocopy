"""Project file tags into existing naming tokens without rewriting native tags."""

from pathlib import Path

from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.models.tags import TagValues, tag_text
from openaudiocopy.core.planning.naming import component, folder_parts, render


def _numbering(tags: TagValues, field: str, totals: tuple[str, str]) -> tuple[str, str]:
    number, _, combined_total = tag_text(tags, field).partition("/")
    total = tag_text(tags, totals[0]) or tag_text(tags, totals[1]) or combined_total
    return number, total


def relative_name(
    path: Path, tags: TagValues, frames: int, settings: NamingSettings | None
) -> Path:
    if settings is None:
        return Path(component(path.stem))

    def text(key: str) -> str:
        return tag_text(tags, key)

    number, track_total = _numbering(tags, "TRACKNUMBER", ("TRACKTOTAL", "TOTALTRACKS"))
    disc_number, disc_total = _numbering(
        tags, "DISCNUMBER", ("DISCTOTAL", "TOTALDISCS")
    )
    if number and (not number.isascii() or not number.isdecimal()):
        raise ValueError("Track number is not usable in a naming template")

    values = {
        "title": text("TITLE") or path.stem,
        "artist": text("ARTIST"),
        "albumartist": text("ALBUMARTIST"),
        "albumtitle": text("ALBUM"),
        "year": text("DATE") or text("YEAR"),
        "genre": text("GENRE"),
        "comment": text("COMMENT"),
        "composer": text("COMPOSER"),
        "albumcomposer": text("COMPOSER"),
        "interpret": text("PERFORMER"),
        "albuminterpret": text("PERFORMER"),
        "cdnumber": disc_number,
        "totalcds": disc_total,
        "numtracks": track_total,
        "cddbtype": "",
        "cddbid": "",
        "tracknr1": number,
        "tracknr2": number.zfill(2) if number else "",
        "tracknr3": number.zfill(3) if number else "",
        "lengthmin": f"{frames // 44100 // 60:02d}",
        "lengthsec": f"{frames // 44100 % 60:02d}",
    }
    return Path(
        *folder_parts(settings, values), render(settings.track, values, settings)
    )
