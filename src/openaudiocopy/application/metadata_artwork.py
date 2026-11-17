"""Route artwork listings and images without provider decisions in the review UI."""

from collections.abc import Mapping
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.accuraterip.metadata import AccurateRipArtworkProvider
from openaudiocopy.external.cover_art import CoverArtProvider
from openaudiocopy.external.ctdb.metadata_artwork import CTDBArtworkProvider
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.library.model import Artwork
from openaudiocopy.metadata.models import (
    ArtworkProvider,
    CoverChoice,
    MetadataCandidate,
)


class ArtworkDownloader(Protocol):
    def fetch(
        self, choice: CoverChoice, cancel: CancellationToken, *, mode: FetchMode
    ) -> Artwork: ...


class MetadataArtwork:
    def __init__(
        self,
        listings: Mapping[str, ArtworkProvider],
        downloads: Mapping[str, ArtworkDownloader],
    ) -> None:
        self.listings = dict(listings)
        self.downloads = dict(downloads)

    def choices(
        self,
        candidate: MetadataCandidate,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> tuple[CoverChoice, ...]:
        result = list(candidate.covers)
        for source in candidate.artwork_sources:
            cancel.check()
            provider = self.listings.get(source.provider)
            if provider is None:
                raise ValueError("Unknown artwork provider")
            result.extend(provider.choices(source.identifier, cancel, mode=mode))
        cancel.check()
        return tuple(dict.fromkeys(result))

    def fetch(
        self, choice: CoverChoice, cancel: CancellationToken, *, mode: FetchMode
    ) -> Artwork:
        provider = self.downloads.get(choice.provider)
        if provider is None:
            raise ValueError("Unknown artwork provider")
        return provider.fetch(choice, cancel, mode=mode)


def metadata_artwork(resources: ResourceClient) -> MetadataArtwork:
    covers = CoverArtProvider(resources)
    return MetadataArtwork(
        listings={"coverartarchive": covers},
        downloads={
            "coverartarchive": covers,
            "accuraterip": AccurateRipArtworkProvider(resources),
            "ctdb": CTDBArtworkProvider(resources),
        },
    )
