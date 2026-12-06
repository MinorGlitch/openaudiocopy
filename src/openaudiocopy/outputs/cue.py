"""Serialize planned CUE records; paths and times come only from output mapping.

The layout follows EAC 1.8's CUE writers: the header and per-track line order,
unquoted CATALOG, ISRC and space-free REM values, FLAGS in the order PRE DCP
4CH, the 80-byte text limit and CRLF line ends. FILE lines name the files
OpenAudioCopy actually writes. See docs/output/AUDIO_OUTPUT.md.
"""

import os
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.constraints import (
    valid_catalog,
    valid_isrc,
    validate_lines,
    validate_size,
)
from openaudiocopy.core.models.output import (
    CueEncoding,
    CueSheet,
    CueTrack,
    validate_cue_time,
)
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR

from .ansi_text import ansi_code_page, ansi_text, code_page_name

NEWLINE = "\r\n"
UTF8_BOM = b"\xef\xbb\xbf"
# EAC cuts a longer TITLE, PERFORMER or REM COMPOSER to 77 bytes plus "...".
TEXT_LIMIT_BYTES = 80
TEXT_KEPT_BYTES = 77
FLAG_ORDER = ("PRE", "DCP", "4CH", "SCMS")

# Album REM fields written after EAC's header, with OpenAudioCopy's warnings.
_EXTRA_REMS = {
    "DISCNUMBER": "DISCNUMBER",
    "DISCTOTAL": "TOTALDISCS",
    "PRE_EMPHASIS": "PRE_EMPHASIS",
    "DEEMPHASIS": "DEEMPHASIS",
}
# Track REM fields; a track has no header of its own.
_TRACK_REMS = {
    "GENRE": "GENRE",
    "DATE": "DATE",
    "COMMENT": "COMMENT",
    "CDDB_DISCID": "DISCID",
    **_EXTRA_REMS,
}

type Tags = tuple[tuple[str, str], ...]


class _SheetText:
    """Converts values to what the sheet's encoding can store."""

    def __init__(self, encoding: CueEncoding) -> None:
        self.code_page = ansi_code_page() if encoding == CueEncoding.ANSI else None
        self.codec = "utf-8" if self.code_page is None else f"cp{self.code_page}"
        self.replaced = False
        self.replaced_filename = False

    def convert(self, value: str, *, filename: bool = False) -> str:
        # CDRWIN has no portable embedded-quote escape. Normalize only the
        # exported text; the native plan and manifest keep the original.
        clean = "".join(c if c.isprintable() else " " for c in value)
        clean = clean.replace('"', "'")
        if self.code_page is None:
            return clean

        stored = ansi_text(clean, self.code_page)
        if stored != clean:
            self.replaced = True
            self.replaced_filename = self.replaced_filename or filename
        return stored

    def quoted(self, value: str, *, limit: bool = False) -> str:
        text = self.convert(value)
        data = text.encode(self.codec)
        if limit and len(data) > TEXT_LIMIT_BYTES:
            kept = data[:TEXT_KEPT_BYTES].decode(self.codec, errors="ignore")
            text = kept + "..."
        return f'"{text}"'

    def rem(self, value: str) -> str:
        # EAC quotes a REM value only when it holds a space.
        text = self.convert(value)
        if not text or " " in text:
            return f'"{text}"'
        return text

    def file(self, filename: str) -> str:
        kind = "MP3" if Path(filename).suffix.lower() == ".mp3" else "WAVE"
        name = self.convert(filename, filename=True)
        return f'FILE "{name}" {kind}'

    def notices(self) -> list[str]:
        if self.code_page is None or not self.replaced:
            return []
        notices = [
            f"Characters that {code_page_name(self.code_page)} cannot represent "
            "were replaced"
        ]
        if self.replaced_filename:
            notices.append(
                "A FILE name with replaced characters does not match its audio file"
            )
        return notices


def _time(sectors: int) -> str:
    validate_cue_time(sectors)
    seconds, frames = divmod(sectors, 75)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes:02d}:{seconds:02d}:{frames:02d}"


def _values(tags: Tags, key: str) -> tuple[str, ...]:
    return tuple(value for name, value in tags if name == key)


def _header_lines(sheet: CueSheet, text: _SheetText) -> list[str]:
    """EAC's album header: REM GENRE, DATE, DISCID, COMMENT, CATALOG and text."""
    tags = sheet.tags
    lines = []

    lines.extend(f"REM GENRE {text.rem(genre)}" for genre in _values(tags, "GENRE"))
    lines.extend(f"REM DATE {text.rem(date)}" for date in _values(tags, "DATE"))
    disc_ids = (sheet.disc_id,) if sheet.disc_id else _values(tags, "CDDB_DISCID")
    lines.extend(f"REM DISCID {text.rem(disc_id)}" for disc_id in disc_ids)
    comments = (sheet.comment,) if sheet.comment else _values(tags, "COMMENT")
    lines.extend(f"REM COMMENT {text.rem(comment)}" for comment in comments)
    lines.extend(
        f"CATALOG {value}" for value in _values(tags, "BARCODE") if valid_catalog(value)
    )

    fields = {key for key, _ in tags}
    limit = sheet.complete_text or sheet.noncompliant
    if sheet.complete_text or sheet.album.performer or "ALBUMARTIST" in fields:
        performer = text.quoted(sheet.album.performer, limit=limit)
        lines.append(f"PERFORMER {performer}")
    if sheet.complete_text or sheet.album.title or "ALBUM" in fields:
        lines.append(f"TITLE {text.quoted(sheet.album.title, limit=limit)}")
    composers = _values(tags, "COMPOSER")
    if sheet.complete_text and not composers:
        composers = ("",)
    lines.extend(
        f"REM COMPOSER {text.quoted(composer, limit=limit)}" for composer in composers
    )
    return lines


def _album_rem_lines(tags: Tags, text: _SheetText) -> list[str]:
    lines = []
    for key, value in tags:
        if key == "BARCODE" and not valid_catalog(value):
            lines.append(f"REM BARCODE {text.rem(value)}")
        elif key == "ISRC":
            lines.append(f"REM ISRC {text.rem(value)}")
        elif key in _EXTRA_REMS:
            lines.append(f"REM {_EXTRA_REMS[key]} {text.rem(value)}")
    return lines


def _track_text_lines(sheet: CueSheet, track: CueTrack, text: _SheetText) -> list[str]:
    """TITLE, PERFORMER, REM COMPOSER, ISRC and the other REM fields, in order."""
    fields = {key for key, _ in track.tags}
    limit = sheet.complete_text or sheet.noncompliant
    lines = []

    if sheet.complete_text or track.title or "TITLE" in fields:
        lines.append(f"    TITLE {text.quoted(track.title, limit=limit)}")
    if sheet.complete_text or track.performer or "ARTIST" in fields:
        lines.append(f"    PERFORMER {text.quoted(track.performer, limit=limit)}")
    composers = _values(track.tags, "COMPOSER")
    if sheet.complete_text and not composers:
        composers = ("",)
    lines.extend(
        f"    REM COMPOSER {text.quoted(composer, limit=limit)}"
        for composer in composers
    )

    lines.extend(
        f"    ISRC {value}"
        for value in _values(track.tags, "ISRC")
        if valid_isrc(value)
    )
    for key, value in track.tags:
        if key == "ISRC" and not valid_isrc(value):
            lines.append(f"    REM ISRC {text.rem(value)}")
        elif key == "BARCODE":
            lines.append(f"    REM BARCODE {text.rem(value)}")
        elif key in _TRACK_REMS:
            lines.append(f"    REM {_TRACK_REMS[key]} {text.rem(value)}")
    return lines


def _track_lines(sheet: CueSheet, text: _SheetText) -> list[str]:
    lines = []
    current_file = None
    for track in sheet.tracks:
        first_file = track.indices[0].filename
        if first_file != current_file:
            lines.append(text.file(first_file))
            current_file = first_file
        lines.append(f"  TRACK {track.number:02d} AUDIO")
        lines.extend(_track_text_lines(sheet, track, text))
        if track.flags:
            flags = sorted(track.flags, key=FLAG_ORDER.index)
            lines.append("    FLAGS " + " ".join(flags))
        if track.silence_pregap_sectors:
            lines.append(f"    PREGAP {_time(track.silence_pregap_sectors)}")

        for index in track.indices:
            if index.filename != current_file:
                lines.append(text.file(index.filename))
                current_file = index.filename
            if index.frame < 0 or index.frame % FRAMES_PER_SECTOR:
                raise ValueError("CUE indices must use whole-sector file positions")
            time = _time(index.frame // FRAMES_PER_SECTOR)
            lines.append(f"    INDEX {index.number:02d} {time}")

        if track.silence_postgap_sectors:
            lines.append(f"    POSTGAP {_time(track.silence_postgap_sectors)}")
    return lines


def render_cue(sheet: CueSheet) -> str:
    """The sheet's text, as its encoding stores it, with CRLF line ends."""
    text = _SheetText(sheet.encoding)
    header = _header_lines(sheet, text)
    rems = _album_rem_lines(sheet.tags, text)
    body = _track_lines(sheet, text)
    warnings = [text.quoted(warning) for warning in sheet.warnings]
    warnings.extend(f'"{notice}"' for notice in text.notices())

    lines = [
        *header,
        *(f"REM WARNING {warning}" for warning in warnings),
        *rems,
        *body,
    ]
    validate_lines(lines)
    result = NEWLINE.join(lines) + NEWLINE
    validate_size(len(result.encode(text.codec)))
    return result


def cue_bytes(sheet: CueSheet) -> bytes:
    """The sheet's file content in its text encoding."""
    text = render_cue(sheet)
    if sheet.encoding == CueEncoding.ANSI:
        data = text.encode(f"cp{ansi_code_page()}")
    elif sheet.encoding == CueEncoding.UTF8_BOM:
        data = UTF8_BOM + text.encode("utf-8")
    else:
        data = text.encode("utf-8")

    validate_size(len(data))
    return data


def write_cue(sheet: CueSheet, destination: Path, cancel: CancellationToken) -> None:
    data = cue_bytes(sheet)
    cancel.check()
    with destination.open("xb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    cancel.check()
