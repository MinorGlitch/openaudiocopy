"""Native naming choices, independent of profiles and filesystem operations."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NamingSettings:
    track: str = "%tracknr2% - %title%"
    folder: str = ""
    image: str = "Audio image"
    cue: str = "%albumtitle%"
    replace_spaces: bool = False


@dataclass(frozen=True, slots=True)
class NamingMetadata:
    year: str = ""
    genre: str = ""
    composer: str = ""
    performer: str = ""
    comment: str = ""
    category: str = ""
    disc_id: str = ""
    disc_number: int | None = None
    disc_count: int | None = None
    first_track: int = 1

    def __post_init__(self) -> None:
        if type(self.first_track) is not int or not 1 <= self.first_track <= 65535:
            raise ValueError("Naming numbers must be positive integers")
        if any(
            n is not None and (type(n) is not int or not 1 <= n <= 65535)
            for n in (self.disc_number, self.disc_count)
        ):
            raise ValueError("Known disc numbers must be positive integers")
        if (
            self.disc_number is not None
            and self.disc_count is not None
            and self.disc_number > self.disc_count
        ):
            raise ValueError("Disc number exceeds disc count")


DEFAULT_NAMING = NamingSettings()
DEFAULT_NAMING_METADATA = NamingMetadata()
