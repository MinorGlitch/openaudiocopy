"""Compression Options' ID3 Tag and Comment pages as native settings."""

from openaudiocopy.core.models.id3 import (
    CommentMode,
    CommentSettings,
    Id3Settings,
    Id3Text,
    Id3v1,
    Id3Version,
)
from openaudiocopy.core.models.naming import NamingMetadata, NamingSettings
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.planning.naming import album_values, render

from .model import SettingsSource


def id3_settings(settings: SettingsSource) -> Id3Settings:
    v1 = Id3v1.NONE
    if settings.get("id3/v1"):
        v1 = Id3v1.V1_1 if settings.get("id3/v1_1") else Id3v1.V1_0
    return Id3Settings(
        version=(
            Id3Version(str(settings.get("id3/version")))
            if settings.get("id3/v2")
            else None
        ),
        v1=v1,
        padding_kb=int(settings.get("id3/padding_kb")),
        text=Id3Text(str(settings.get("id3/text"))),
        track_total=bool(settings.get("id3/track_total")),
        unsynchronisation=bool(settings.get("id3/unsynchronisation")),
        cover=bool(settings.get("id3/cover")),
        separate_values=settings.get("id3/repeated") == "separate",
    )


def comment_settings(settings: SettingsSource) -> CommentSettings:
    return CommentSettings(
        mode=CommentMode(str(settings.get("comment/mode"))),
        text=str(settings.get("comment/text")),
    )


def check_cover_name(settings: SettingsSource) -> None:
    """Refuse a cover naming scheme that cannot make a file name, as EAC does."""
    if not settings.get("id3/cover_to_folder"):
        return
    template = str(settings.get("id3/cover_name"))
    values = album_values(AlbumMetadata("Album", "Artist"), NamingMetadata(), 12)
    try:
        render(template, values, NamingSettings())
    except ValueError as error:
        raise ValueError(f"Invalid Filename! Cover naming scheme: {error}") from error
