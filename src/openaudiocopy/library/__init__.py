"""Native library records and persistence, independent of Qt and EAC storage."""

from .model import AlbumMetadata, Artwork, DiscIdentifier, DiscRecord, TrackRecord

__all__ = ["AlbumMetadata", "Artwork", "DiscIdentifier", "DiscRecord", "TrackRecord"]
