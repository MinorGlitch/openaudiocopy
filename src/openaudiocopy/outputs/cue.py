"""Serialize planned CUE records; paths and times come only from output mapping."""

import os
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.cue.constraints import (
    valid_catalog,
    valid_isrc,
    validate_lines,
    validate_size,
)
from openaudiocopy.core.models.output import CueSheet, validate_cue_time
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR


def _quoted(text: str, *, eac_limit: bool = False) -> str:
    # CDRWIN has no portable embedded-quote escape. Normalize only the exported
    # text; retain the original metadata in the native plan/manifest.
    clean = "".join(c if c.isprintable() else " " for c in text)
    if eac_limit and len(clean.encode("utf-8")) > 80:
        clean = clean.encode("utf-8")[:77].decode("utf-8", errors="ignore") + "..."
    return '"' + clean.replace('"', "'") + '"'


def _time(sectors: int) -> str:
    validate_cue_time(sectors)
    seconds, frames = divmod(sectors, 75)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes:02d}:{seconds:02d}:{frames:02d}"


def _metadata_lines(
    tags: tuple[tuple[str, str], ...],
    indent: str = "",
    *,
    eac_limit: bool = False,
) -> list[str]:
    names = {
        "GENRE": "GENRE",
        "DATE": "DATE",
        "COMMENT": "COMMENT",
        "DISCNUMBER": "DISCNUMBER",
        "DISCTOTAL": "TOTALDISCS",
        "CDDB_DISCID": "DISCID",
        "PRE_EMPHASIS": "PRE_EMPHASIS",
        "DEEMPHASIS": "DEEMPHASIS",
    }
    lines = []
    for key, value in tags:
        if key == "COMPOSER":
            composer = _quoted(value, eac_limit=eac_limit)
            lines.append(f"{indent}REM COMPOSER {composer}")
        elif key == "BARCODE":
            command = (
                "CATALOG" if not indent and valid_catalog(value) else "REM BARCODE"
            )
            lines.append(f"{indent}{command} {_quoted(value)}")
        elif key == "ISRC":
            command = "ISRC" if indent and valid_isrc(value) else "REM ISRC"
            lines.append(f"{indent}{command} {_quoted(value)}")
        elif key in names:
            lines.append(f"{indent}REM {names[key]} {_quoted(value)}")
    return lines


def _file_line(filename: str) -> str:
    kind = "MP3" if Path(filename).suffix.lower() == ".mp3" else "WAVE"
    return f"FILE {_quoted(filename)} {kind}"


def render_cue(sheet: CueSheet) -> str:
    lines = [
        "REM CREATED_BY OpenAudioCopy",
        f"REM SOURCE_SESSION {sheet.session_number}",
    ]
    lines.extend(f"REM WARNING {_quoted(warning)}" for warning in sheet.warnings)
    album_fields = {key for key, _ in sheet.tags}
    if sheet.album.title or "ALBUM" in album_fields:
        lines.append(f"TITLE {_quoted(sheet.album.title)}")
    if sheet.album.performer or "ALBUMARTIST" in album_fields:
        lines.append(f"PERFORMER {_quoted(sheet.album.performer)}")
    lines.extend(_metadata_lines(sheet.tags))
    album_composer = any(key == "COMPOSER" for key, _ in sheet.tags)
    current_file = None
    for track in sheet.tracks:
        first_file = track.indices[0].filename
        if first_file != current_file:
            lines.append(_file_line(first_file))
            current_file = first_file
        lines.append(f"  TRACK {track.number:02d} AUDIO")
        track_fields = {key for key, _ in track.tags}
        track_composer = "COMPOSER" in track_fields
        metadata = bool(track.title or track.performer or track_composer)
        eac_metadata = metadata and sheet.noncompliant
        if track.title or "TITLE" in track_fields or eac_metadata:
            lines.append(
                f"    TITLE {_quoted(track.title, eac_limit=sheet.noncompliant)}"
            )
        if track.performer or "ARTIST" in track_fields or eac_metadata:
            performer = _quoted(track.performer, eac_limit=sheet.noncompliant)
            lines.append(f"    PERFORMER {performer}")
        if eac_metadata and not track_composer and not album_composer:
            lines.append('    REM COMPOSER ""')
        lines.extend(_metadata_lines(track.tags, "    ", eac_limit=sheet.noncompliant))
        if track.flags:
            lines.append("    FLAGS " + " ".join(track.flags))
        if track.silence_pregap_sectors:
            lines.append(f"    PREGAP {_time(track.silence_pregap_sectors)}")
        for index in track.indices:
            if index.filename != current_file:
                lines.append(_file_line(index.filename))
                current_file = index.filename
            if index.frame < 0 or index.frame % FRAMES_PER_SECTOR:
                raise ValueError("CUE indices must use whole-sector file positions")
            time = _time(index.frame // FRAMES_PER_SECTOR)
            lines.append(f"    INDEX {index.number:02d} {time}")
        if track.silence_postgap_sectors:
            lines.append(f"    POSTGAP {_time(track.silence_postgap_sectors)}")
    newline = "\r\n" if sheet.noncompliant else "\n"
    validate_lines(lines)
    text = newline.join(lines) + newline
    validate_size(len(text.encode("utf-8")))
    return text


def write_cue(sheet: CueSheet, destination: Path, cancel: CancellationToken) -> None:
    text = render_cue(sheet)
    cancel.check()
    with destination.open("x", encoding="utf-8", newline="") as output:
        output.write(text)
        output.flush()
        os.fsync(output.fileno())
    cancel.check()
