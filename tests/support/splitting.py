"""A cue sheet, its audio and tagged sources for splitting tests."""

from pathlib import Path

from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.models.tags import TagValues
from support.audio import write_audio

ALBUM_TAGS = (
    ("ALBUM", "Embedded album"),
    ("ALBUMARTIST", "Ensemble One"),
    ("ALBUMARTIST", "Ensemble; Literal"),
    ("ALBUMARTIST", "Ensemble One"),
    ("COMPOSER", "Composer One"),
    ("COMPOSER", "Composer Two"),
    ("GENRE", "First genre"),
    ("GENRE", "Second genre"),
)


def track_tags(number: int) -> TagValues:
    return ALBUM_TAGS + (
        ("TITLE", f"Embedded title {number}"),
        ("ARTIST", f"Artist {number}"),
        ("ARTIST", "Artist; Literal"),
        ("ARTIST", f"Artist {number}"),
    )


def tagged_sources(tmp_path: Path, count: int = 1) -> Path:
    text = 'TITLE "CUE album"\nPERFORMER "CUE album artist"\n'
    for number in range(1, count + 1):
        write_audio(tmp_path / f"source{number}.flac", PCM, track_tags(number))
        text += (
            f'FILE "source{number}.flac" WAVE\nTRACK {number:02d} AUDIO\n'
            f'TITLE "CUE title {number}"\nPERFORMER "CUE artist"\n'
            'REM GENRE "CUE genre"\n'
            "INDEX 00 00:00:00\nINDEX 01 00:00:02\nINDEX 02 00:00:06\n"
        )
    cue = tmp_path / "source.cue"
    cue.write_text(text)
    return cue


def values(tags: TagValues, key: str) -> tuple[str, ...]:
    return tuple(value for name, value in tags if name == key)


PCM = b"".join(bytes((sector, 0, 250 - sector, 0)) * 588 for sector in range(12))


CUE = """REM GENRE "Rock"
REM GENRE "Alternative"
TITLE "An album"
PERFORMER "An artist"
FILE "image.wav" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    ISRC GBABC2600001
    INDEX 00 00:00:00
    INDEX 01 00:00:02
    INDEX 02 00:00:04
  TRACK 02 AUDIO
    TITLE "Second"
    INDEX 00 00:00:06
    INDEX 01 00:00:08
    INDEX 02 00:00:10
"""


EXPECTED = {
    SplitMode.WITH_GAPS: [(2, 8), (8, 12)],
    SplitMode.CORRECTED: [(0, 6), (6, 12)],
    SplitMode.WITHOUT_GAPS: [(2, 6), (8, 12)],
    SplitMode.INDICES: [(0, 2), (2, 4), (4, 6), (6, 8), (8, 10), (10, 12)],
}


def fixture(
    tmp_path: Path, arrangement: str, flac: bool = False, tail: bytes = b""
) -> Path:
    suffix = ".flac" if flac else ".wav"
    cue = CUE.replace("image.wav", "image" + suffix)
    if arrangement == "single":
        write_audio(tmp_path / ("image" + suffix), PCM + tail)
    else:
        split = 8 if arrangement == "noncompliant" else 6
        write_audio(tmp_path / ("image" + suffix), PCM[: split * 2352])
        write_audio(tmp_path / ("second" + suffix), PCM[split * 2352 :] + tail)
        if arrangement == "noncompliant":
            cue = cue.replace(
                "    INDEX 01 00:00:08",
                f'FILE "second{suffix}" WAVE\n    INDEX 01 00:00:00',
            ).replace("INDEX 02 00:00:10", "INDEX 02 00:00:02")
        else:
            cue = (
                cue.replace(
                    "  TRACK 02 AUDIO", f'FILE "second{suffix}" WAVE\n  TRACK 02 AUDIO'
                )
                .replace("INDEX 00 00:00:06", "INDEX 00 00:00:00")
                .replace("INDEX 01 00:00:08", "INDEX 01 00:00:02")
                .replace("INDEX 02 00:00:10", "INDEX 02 00:00:04")
            )
    path = tmp_path / "album.cue"
    path.write_text(cue)
    return path
