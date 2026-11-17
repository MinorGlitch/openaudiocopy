from pathlib import Path

from openaudiocopy.audiofiles.tagging.adapter import inspect_tags
from openaudiocopy.audiofiles.tagging.model import PrefixTags


def read_prefix_tags(path: Path) -> PrefixTags:
    """Prefix-preservation tests require the original FLAC/ID3 layout."""
    metadata = inspect_tags(path)
    assert isinstance(metadata, PrefixTags)
    return metadata
