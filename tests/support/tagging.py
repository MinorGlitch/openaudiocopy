from pathlib import Path

import pytest

from openaudiocopy.audiofiles.tagging.adapter import inspect_tags
from openaudiocopy.audiofiles.tagging.model import PrefixTags

# A test of one container format encodes only that format's tagged input.
FLAC_INPUT = pytest.mark.parametrize("tagged_file", ["flac"], indirect=True)
ID3_INPUT = pytest.mark.parametrize("tagged_file", ["mp3"], indirect=True)


def read_prefix_tags(path: Path) -> PrefixTags:
    """Prefix-preservation tests require the original FLAC/ID3 layout."""
    metadata = inspect_tags(path)
    assert isinstance(metadata, PrefixTags)
    return metadata
