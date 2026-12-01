from pathlib import Path

import pytest
from support.encoding import PNG, pcm_input

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import (
    AudioPicture,
    AudioTags,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.encoding.adapter import adapter_for
from openaudiocopy.encoding.input import prepare_metadata


@pytest.fixture(params=("flac", "mp3"))
def tagged_file(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    source = pcm_input(tmp_path)
    codec = request.param
    preset = (
        OutputPreset()
        if codec == "flac"
        else OutputPreset(identifier="mp3", settings=Mp3Settings())
    )
    tags = AudioTags(
        (
            ("TITLE", "Original"),
            ("ARTIST", "One"),
            ("ARTIST", "Two"),
            ("COMPOSER", "First"),
            ("COMPOSER", "Second"),
            ("ALBUM", "Album"),
            ("TRACKNUMBER", "2"),
            ("X-CUSTOM", "Keep me"),
        ),
        (AudioPicture(PNG, 3, "Front"), AudioPicture(PNG, 4, "Back")),
    )
    path = tmp_path / ("original." + codec)
    adapter = adapter_for(preset)
    cancel = CancellationToken()
    adapter.encode(
        source.path,
        path,
        source.digest,
        prepare_metadata(tags, preset),
        preset,
        adapter.resolve(preset, cancel),
        cancel,
        lambda *_: None,
    )
    return path
