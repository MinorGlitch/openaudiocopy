"""Known metadata sources and their availability, independent of Qt."""

from dataclasses import dataclass
from enum import StrEnum


class Submission(StrEnum):
    """How Submit CD Information reaches a provider."""

    NONE = "none"
    # OAC sends the CD information itself.
    DIRECT = "direct"
    # The provider takes it on its website, where the user finishes the edit.
    WEBSITE = "website"


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    identifier: str
    name: str
    available: bool = True
    online: bool = True
    submission: Submission = Submission.NONE


PROVIDERS = (
    ProviderInfo("musicbrainz", "MusicBrainz", submission=Submission.WEBSITE),
    ProviderInfo("local", "Local library", online=False),
    ProviderInfo("accuraterip", "AccurateRip metadata"),
    ProviderInfo("ctdb", "CUETools DB"),
    ProviderInfo("freedb", "GNUDB", submission=Submission.DIRECT),
    ProviderInfo("gd3", "GD3"),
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
