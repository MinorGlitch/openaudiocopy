"""File-format capabilities shared by planning, file tools and their selectors."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class AudioFormat:
    codec: str
    label: str
    suffixes: tuple[str, ...]
    lossless: bool
    tags: bool

    @property
    def extension(self) -> str:
        return self.suffixes[0]


FORMATS = (
    AudioFormat("wav", "WAV", (".wav", ".wave"), True, False),
    AudioFormat("flac", "FLAC", (".flac",), True, True),
    AudioFormat("mp3", "MP3", (".mp3",), False, True),
    AudioFormat("alac", "ALAC", (".m4a",), True, True),
    AudioFormat("opus", "Opus", (".opus",), False, True),
)


def format_for_codec(codec: str) -> AudioFormat:
    for item in FORMATS:
        if item.codec == codec:
            return item
    raise ValueError(f"Unsupported audio codec: {codec}")


def format_for_path(path: Path) -> AudioFormat:
    for item in FORMATS:
        if path.suffix.lower() in item.suffixes:
            return item
    raise ValueError(f"Unsupported audio file: {path.name}")


def audio_filter(*, lossless: bool = False, tagged: bool = False) -> str:
    patterns = " ".join(
        "*" + suffix
        for item in FORMATS
        if (not lossless or item.lossless) and (not tagged or item.tags)
        for suffix in item.suffixes
    )
    return f"Audio files ({patterns})"
