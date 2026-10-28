"""Known metadata sources and their availability, independent of Qt."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    identifier: str
    name: str
    available: bool = True
    online: bool = True


PROVIDERS = (
    ProviderInfo("musicbrainz", "MusicBrainz"),
    ProviderInfo("local", "Local library", online=False),
    ProviderInfo("accuraterip", "AccurateRip metadata", available=False),
    ProviderInfo("ctdb", "CUETools DB", available=False),
    ProviderInfo("freedb", "freedb", available=False),
    ProviderInfo("gd3", "GD3", available=False),
)


def provider_info(identifier: str) -> ProviderInfo:
    # Disc acquisition uses the same review UI without becoming an online source
    # in the toolbar's metadata-provider selection.
    if identifier == "cdtext":
        return ProviderInfo("cdtext", "CD-Text", online=False)
    for provider in PROVIDERS:
        if provider.identifier == identifier:
            return provider
    raise ValueError("Unknown metadata provider")
