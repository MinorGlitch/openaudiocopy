"""Library metadata can be incomplete; extraction geometry cannot be invented."""

import hashlib
import json
from dataclasses import asdict, dataclass, field, fields
from uuid import UUID, uuid4

from openaudiocopy.core.models.checksums import ChecksumResult
from openaudiocopy.core.models.disc import toc_fingerprint
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.tags import TagValues
from openaudiocopy.core.models.units import SectorAddress, SectorCount

# Library geometry is archived metadata, not a certification of a physical CD.
# Device adapters validate the medium before extraction. Avoid a 100-minute
# library cap that would discard longer archived records.
MAX_SECTOR = 2**31 - 1


def _text(value: str | None) -> None:
    if value is not None and (
        not isinstance(value, str) or len(value) > 1_000_000 or "\0" in value
    ):
        raise ValueError("Metadata text is too long or contains a null character")


@dataclass(frozen=True, slots=True)
class AlbumMetadata:
    title: str | None = None
    artist: str | None = None
    composer: str | None = None
    performer: str | None = None
    conductor: str | None = None
    ensemble: str | None = None
    publisher: str | None = None
    year: str | None = None
    genre: str | None = None
    comment: str | None = None
    category: str | None = None
    upc: str | None = None
    extended: str | None = None
    disc_number: int | None = None
    disc_count: int | None = None
    track_number_start: int | None = None
    various_artists: bool | None = None

    def __post_init__(self) -> None:
        for attribute in fields(self):
            if attribute.name not in (
                "disc_number",
                "disc_count",
                "track_number_start",
                "various_artists",
            ):
                _text(getattr(self, attribute.name))

        if self.various_artists is not None and type(self.various_artists) is not bool:
            raise ValueError("Various-artists flag must be a boolean")

        for value in (self.disc_number, self.disc_count, self.track_number_start):
            if value is not None and (
                type(value) is not int or not 1 <= value <= 65535
            ):
                raise ValueError("Disc and display track numbers must be positive")

        if (
            self.disc_number is not None
            and self.disc_count is not None
            and self.disc_number > self.disc_count
        ):
            raise ValueError("Disc number exceeds the disc count")


@dataclass(frozen=True, slots=True)
class TrackRecord:
    number: int
    title: str | None = None
    artist: str | None = None
    composer: str | None = None
    extended: str | None = None
    start: SectorAddress | None = None
    duration: SectorCount | None = None
    tags: TagValues = ()

    def __post_init__(self) -> None:
        AudioTags(values=self.tags)
        if type(self.number) is not int or not 1 <= self.number <= 99:
            raise ValueError("Track number must be between 1 and 99")

        for value in (self.title, self.artist, self.composer, self.extended):
            _text(value)

        if self.start is not None and (
            type(self.start) is not int or not -150 <= self.start <= MAX_SECTOR
        ):
            raise ValueError("Track start is outside the supported address range")

        if self.duration is not None and (
            type(self.duration) is not int or not 0 < self.duration <= MAX_SECTOR
        ):
            raise ValueError("Track duration must be a positive CD sector count")


@dataclass(frozen=True, slots=True, order=True)
class DiscIdentifier:
    scheme: str
    value: str

    def __post_init__(self) -> None:
        _text(self.scheme)
        _text(self.value)

        if (
            not self.scheme
            or not self.value
            or len(self.scheme) > 64
            or len(self.value) > 256
        ):
            raise ValueError("Invalid external disc identifier")


@dataclass(frozen=True, slots=True)
class Artwork:
    data: bytes
    media_type: str
    role: str = "front"

    def __post_init__(self) -> None:
        if (
            not isinstance(self.data, bytes)
            or not self.data
            or len(self.data) > 32 * 1024 * 1024
        ):
            raise ValueError("Artwork must contain at most 32 MiB")

        if self.media_type not in (
            "image/jpeg",
            "image/png",
            "image/bmp",
            "image/gif",
            "image/webp",
            "application/octet-stream",
        ):
            raise ValueError("Unsupported artwork media type")

        if self.role not in ("front", "back", "booklet", "other"):
            raise ValueError("Unknown artwork role")

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True, slots=True)
class DiscRecord:
    metadata: AlbumMetadata = field(default_factory=AlbumMetadata)
    tracks: tuple[TrackRecord, ...] = ()
    lead_out: SectorAddress | None = None
    identifiers: tuple[DiscIdentifier, ...] = ()
    artwork: tuple[Artwork, ...] = ()
    identifier: str = field(default_factory=lambda: str(uuid4()))
    checksums: tuple[ChecksumResult, ...] = ()
    tags: TagValues = ()

    def __post_init__(self) -> None:
        UUID(self.identifier)
        AudioTags(values=self.tags)
        numbers = {track.number for track in self.tracks}
        if len(self.checksums) > 10_000 or any(
            c.track_number not in numbers for c in self.checksums
        ):
            raise ValueError(
                "Checksum history exceeds the limit or refers to a missing track"
            )

        object.__setattr__(
            self,
            "checksums",
            tuple(
                sorted(
                    set(self.checksums),
                    key=lambda value: (
                        value.track_number,
                        value.purpose,
                        value.fingerprint,
                    ),
                )
            ),
        )

        if (
            len(self.tracks) > 99
            or len(self.artwork) > 32
            or len(self.identifiers) > 32
        ):
            raise ValueError("Disc record exceeds the supported size")

        if self.lead_out is not None and (
            type(self.lead_out) is not int or not 0 < self.lead_out <= MAX_SECTOR
        ):
            raise ValueError("Invalid disc lead-out")

        for previous, current in zip(self.tracks, self.tracks[1:], strict=False):
            if current.number <= previous.number:
                raise ValueError("Tracks must have increasing unique numbers")

            if (
                previous.start is not None
                and current.start is not None
                and current.start <= previous.start
            ):
                raise ValueError("Track starts must be increasing")

            if (
                previous.start is not None
                and previous.duration is not None
                and current.start is not None
                and previous.start + previous.duration > current.start
            ):
                raise ValueError("Track extents overlap")

        if self.tracks and self.lead_out is not None:
            last = self.tracks[-1]
            if last.start is not None and last.start >= self.lead_out:
                raise ValueError("Last track starts beyond lead-out")

            if (
                last.start is not None
                and last.duration is not None
                and last.start + last.duration > self.lead_out
            ):
                raise ValueError("Last track extends beyond lead-out")

    @property
    def toc_hash(self) -> str | None:
        if (
            not self.tracks
            or self.lead_out is None
            or any(track.start is None for track in self.tracks)
        ):
            return None

        if any(
            b.number != a.number + 1
            for a, b in zip(self.tracks, self.tracks[1:], strict=False)
        ):
            return None

        geometry = tuple(
            (t.number, t.start) for t in self.tracks if t.start is not None
        )
        return toc_fingerprint(geometry, self.lead_out)

    @property
    def content_hash(self) -> str:
        contents = {
            "metadata": asdict(self.metadata),
            "tags": self.tags,
            "tracks": [asdict(track) for track in self.tracks],
            "lead_out": self.lead_out,
            "identifiers": [asdict(value) for value in sorted(set(self.identifiers))],
            "artwork": [(art.digest, art.media_type, art.role) for art in self.artwork],
            "checksums": sorted({value.fingerprint for value in self.checksums}),
        }

        return hashlib.sha256(
            json.dumps(contents, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
