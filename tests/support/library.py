"""Library records for library tests."""

from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.library.model import (
    AlbumMetadata,
    Artwork,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)


def disc(title: str = "Album", *, start: int = 0) -> DiscRecord:
    return DiscRecord(
        AlbumMetadata(title=title, artist="Artist", comment="", conductor="Conductor"),
        (
            TrackRecord(
                1, "Track", start=SectorAddress(start), duration=SectorCount(15000)
            ),
        ),
        SectorAddress(start + 15000),
        (DiscIdentifier("cddb", "12345678"),),
        (Artwork(b"synthetic image bytes", "application/octet-stream"),),
    )
