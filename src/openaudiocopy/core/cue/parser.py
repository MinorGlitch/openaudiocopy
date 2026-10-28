"""Bounded exact-keyword CUE parser; no filesystem or audio processing."""

import re
from dataclasses import dataclass, field

from openaudiocopy.core.models.output import AlbumMetadata, CueIndex
from openaudiocopy.core.models.tags import TagValues, tag_text
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, SampleFramePosition

from .constraints import MAX_CUE_BYTES as MAX_CUE_BYTES
from .constraints import valid_catalog, valid_isrc, validate_lines, validate_size
from .model import CueDocument, Track

MAX_CUE_FILES = 99 * 100  # Every possible track/index may name its own file.
_TEXT = {"TITLE": "title", "PERFORMER": "performer", "SONGWRITER": "composer"}
_REM_TAGS = {
    "GENRE": "GENRE",
    "DATE": "DATE",
    "COMMENT": "COMMENT",
    "COMPOSER": "COMPOSER",
    "DISCNUMBER": "DISCNUMBER",
    "TOTALDISCS": "DISCTOTAL",
    "DISCID": "CDDB_DISCID",
    "BARCODE": "BARCODE",
    "ISRC": "ISRC",
}


def _metadata_tags(
    text: dict[str, str], tags: list[tuple[str, str]], *, album: bool = False
) -> TagValues:
    names = {
        "title": "ALBUM" if album else "TITLE",
        "performer": "ALBUMARTIST" if album else "ARTIST",
        "composer": "COMPOSER",
    }
    present = {key for key, _ in tags}
    # Presence is meaningful: an empty declaration can explicitly clear a
    # field. REM values retain their order and take precedence over text fields.
    return tuple(tags) + tuple(
        (key, text[field])
        for field, key in names.items()
        if field in text and key not in present
    )


@dataclass
class _Track:
    number: int
    indices: list[CueIndex] = field(default_factory=list)
    text: dict[str, str] = field(default_factory=dict)
    gaps: dict[str, int] = field(default_factory=dict)
    flags: tuple[str, ...] = ()
    tags: list[tuple[str, str]] = field(default_factory=list)

    def finish(self) -> Track:
        if not any(index.number == 1 for index in self.indices):
            raise ValueError(f"Track {self.number:02d} needs INDEX 01")
        if "PREGAP" in self.gaps and any(i.number == 0 for i in self.indices):
            raise ValueError("A track cannot have both PREGAP and stored INDEX 00")

        tags = _metadata_tags(self.text, self.tags)

        return Track(
            number=self.number,
            indices=tuple(self.indices),
            title=self.text.get("title", ""),
            performer=self.text.get("performer", ""),
            composer=tag_text(tags, "COMPOSER"),
            pregap=self.gaps.get("PREGAP", 0),
            postgap=self.gaps.get("POSTGAP", 0),
            flags=self.flags,
            tags=tags,
        )


def _tokens(text: str) -> list[str]:
    tokens = []
    while text:
        text = text.lstrip()
        if not text:
            break
        if text.startswith('"'):
            end = text.find('"', 1)
            if end < 0 or (end + 1 < len(text) and not text[end + 1].isspace()):
                raise ValueError("Malformed quoted CUE value")
            tokens.append(text[1:end])
            text = text[end + 1 :]
        else:
            match = re.match(r'[^\s"]+', text)
            if match is None:
                raise ValueError("Malformed CUE value")
            tokens.append(match[0])
            text = text[match.end() :]
    return tokens


def _time(value: str) -> int:
    match = re.fullmatch(r"(\d{1,2}):(\d{2}):(\d{2})", value)
    if match is None:
        raise ValueError("Use CUE times in MM:SS:FF format")
    minutes, seconds, frames = map(int, match.groups())
    if seconds >= 60 or frames >= 75:
        raise ValueError("CUE seconds must be below 60 and frames below 75")
    return (minutes * 60 + seconds) * 75 + frames


def parse_cue(data: bytes, *, encoding: str = "auto") -> CueDocument:
    validate_size(len(data))
    if encoding not in ("auto", "utf-8-sig", "cp1252"):
        raise ValueError("Unsupported CUE text encoding")
    codec = encoding
    if codec == "auto":
        codec = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = data.decode(codec)
    except UnicodeError as error:
        raise ValueError("CUE text is not Unicode; select its text encoding") from error
    if any(ord(char) < 32 and char not in "\r\n\t" for char in text):
        raise ValueError("CUE text contains control characters")
    lines = text.splitlines()
    validate_lines(lines)

    files: list[str] = []
    tracks: list[_Track] = []
    album: dict[str, str] = {}
    tags: list[tuple[str, str]] = []
    warnings: list[str] = []
    current_file = ""
    current: _Track | None = None
    positions: dict[str, int] = {}
    for line_number, line in enumerate(lines, 1):
        try:
            parts = _tokens(line)
            if not parts:
                continue
            command, values = parts[0].upper(), parts[1:]
            if command == "REM":
                if not values:
                    continue
                key = values[0].upper()
                value = " ".join(values[1:])
                if key in _REM_TAGS:
                    target = current.tags if current is not None else tags
                    target.append((_REM_TAGS[key], value))
                    if key == "COMPOSER" and current is not None:
                        current.text["composer"] = value
                continue
            if command == "FILE" and len(values) == 2:
                filename, kind = values
                if not filename or kind.upper() not in ("WAVE", "FLAC", "MP3"):
                    raise ValueError(
                        "Only WAV, FLAC and MP3 CUE audio sources are supported"
                    )
                if filename != current_file:
                    if filename in files:
                        raise ValueError("CUE FILE order returns to an earlier source")
                    files.append(filename)
                    if len(files) > MAX_CUE_FILES:
                        raise ValueError("CUE sheet references too many audio files")
                current_file = filename
            elif command == "TRACK" and len(values) == 2:
                if (
                    not current_file
                    or not values[0].isdigit()
                    or values[1].upper() != "AUDIO"
                ):
                    raise ValueError(
                        "TRACK needs an audio FILE and an AUDIO track number"
                    )
                number = int(values[0])
                if not 1 <= number <= 99 or (tracks and number <= tracks[-1].number):
                    raise ValueError("Track numbers must increase within 01–99")
                current = _Track(number)
                tracks.append(current)
            elif command == "INDEX" and len(values) == 2:
                if current is None or not values[0].isdigit():
                    raise ValueError("INDEX needs a track and a numeric index")
                number = int(values[0])
                if not 0 <= number <= 99 or (
                    current.indices and number <= current.indices[-1].number
                ):
                    raise ValueError("Index numbers must increase within 00–99")
                position = _time(values[1]) * FRAMES_PER_SECTOR
                if position < positions.get(current_file, 0):
                    raise ValueError("CUE positions go backwards within a file")
                positions[current_file] = position
                current.indices.append(
                    CueIndex(number, current_file, SampleFramePosition(position))
                )
            elif command in _TEXT and len(values) == 1:
                target = current.text if current is not None else album
                key = _TEXT[command]
                if key in target:
                    raise ValueError(f"Duplicate {command}")
                target[key] = values[0]
            elif command in ("PREGAP", "POSTGAP") and len(values) == 1:
                if current is None or command in current.gaps:
                    raise ValueError(f"{command} needs one declaration per track")
                if command == "PREGAP" and current.indices:
                    raise ValueError("PREGAP must precede the track's indices")
                current.gaps[command] = _time(values[0])
            elif command == "FLAGS" and values:
                if (
                    current is None
                    or current.flags
                    or any(
                        flag.upper() not in ("DCP", "PRE", "4CH", "SCMS")
                        for flag in values
                    )
                ):
                    raise ValueError("Invalid track FLAGS")
                current.flags = tuple(v.upper() for v in values)
            elif command == "ISRC" and len(values) == 1 and current is not None:
                if not valid_isrc(values[0]):
                    raise ValueError("Invalid track ISRC")
                current.tags.append(("ISRC", values[0].upper()))
            elif command == "CATALOG" and len(values) == 1 and current is None:
                if not valid_catalog(values[0]):
                    raise ValueError("CATALOG must contain thirteen digits")
                tags.append(("BARCODE", values[0]))
            elif command == "CDTEXTFILE" and len(values) == 1:
                warnings.append(
                    "External CD-TEXT is not imported; CUE text fields are used."
                )
            else:
                raise ValueError(f"Unsupported or malformed CUE command: {command}")
        except ValueError as error:
            raise ValueError(f"CUE line {line_number}: {error}") from error

    if not tracks:
        raise ValueError("CUE sheet contains no audio tracks")
    finished = tuple(track.finish() for track in tracks)
    referenced = {index.filename for track in finished for index in track.indices}
    if referenced != set(files):
        raise ValueError("Every CUE audio file must contain at least one index")
    if any(track.pregap or track.postgap for track in finished):
        warnings.append(
            "Declared PREGAP/POSTGAP silence is not recorded audio "
            "and is not synthesized when splitting."
        )
    return CueDocument(
        tuple(files),
        finished,
        AlbumMetadata(album.get("title", ""), album.get("performer", "")),
        _metadata_tags(album, tags, album=True),
        tuple(dict.fromkeys(warnings)),
    )
