"""Playlist preferences and resolved entries independent of encoders or Qt."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class PlaylistSettings:
    enabled: bool = False
    extended: bool = True
    utf8: bool = True

    def __post_init__(self) -> None:
        if any(
            type(value) is not bool
            for value in (self.enabled, self.extended, self.utf8)
        ):
            raise ValueError("Playlist settings must be boolean")

    @property
    def extension(self) -> str:
        return ".m3u8" if self.utf8 else ".m3u"


DEFAULT_PLAYLIST = PlaylistSettings()


@dataclass(frozen=True, slots=True)
class PlaylistEntry:
    path: Path
    frames: int
    title: str

    def __post_init__(self) -> None:
        if type(self.frames) is not int or self.frames < 0:
            raise ValueError("Playlist duration must use nonnegative sample frames")
        if not isinstance(self.path, Path) or not isinstance(self.title, str):
            raise ValueError("Invalid playlist entry")
