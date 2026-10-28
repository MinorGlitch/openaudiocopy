"""Translate persisted catalog choices into the engine's validated settings."""

from openaudiocopy.core.models.catalog import CatalogSettings

from .model import SettingsSnapshot


def catalog_settings(snapshot: SettingsSnapshot) -> CatalogSettings:
    return CatalogSettings(
        start_seconds=int(snapshot.get("catalog/start")),
        length_seconds=int(snapshot.get("catalog/length")),
        fade_in_seconds=int(snapshot.get("catalog/fade_in")),
        fade_out_seconds=int(snapshot.get("catalog/fade_out")),
    )
