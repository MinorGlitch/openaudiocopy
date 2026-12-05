"""The images a disc label can be made from."""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.cover_art import CoverArtProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import Artwork, DiscIdentifier

# Online disc images worth offering for one album.
MAX_DISC_IMAGES = 8
ROLE_CAPTIONS = {"front": "Front cover", "back": "Back cover"}


@dataclass(frozen=True, slots=True)
class LabelImage:
    caption: str
    data: bytes
    # A photo or scan of the disc itself, which Find Disc in Photo can crop.
    disc: bool = False


def album_images(artwork: tuple[Artwork, ...]) -> tuple[LabelImage, ...]:
    """The album's own artwork, front cover first."""
    ordered = sorted(artwork, key=lambda item: item.role != "front")
    return tuple(
        LabelImage(ROLE_CAPTIONS.get(item.role, "Artwork"), item.data)
        for item in ordered
    )


def online_disc_images(
    identifiers: tuple[DiscIdentifier, ...],
    covers: CoverArtProvider,
    cancel: CancellationToken,
    mode: FetchMode,
) -> tuple[LabelImage, ...]:
    """The Cover Art Archive's pictures of the disc itself for the album's
    MusicBrainz releases."""
    releases = dict.fromkeys(
        item.value for item in identifiers if item.scheme == "musicbrainz-release"
    )
    images: list[LabelImage] = []
    for release in releases:
        for choice in covers.choices(release, cancel, mode=mode):
            if "Medium" not in choice.types or len(images) >= MAX_DISC_IMAGES:
                continue
            artwork = covers.fetch(choice, cancel, mode=mode)
            images.append(LabelImage("Disc (online)", artwork.data, disc=True))
    return tuple(images)
