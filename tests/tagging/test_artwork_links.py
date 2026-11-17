from pathlib import Path
from urllib.parse import urljoin

import pytest

from openaudiocopy.audiofiles.tagging.links import relocate_picture_link


@pytest.mark.parametrize(
    "reference",
    (
        b"cover.png",
        b"../art/Front%20cover.png?size=1#front",
        b"covers/question%3Fmark%23hash.png",
        b"./art:front.png",
    ),
)
def test_relative_link_keeps_uri_target_without_accessing_artwork(
    tmp_path: Path, reference: bytes
) -> None:
    source = tmp_path / "Music & audio" / "source.flac"
    destination = tmp_path / "Moved" / "Album" / "renamed.flac"
    relocated = relocate_picture_link(reference, source, destination)

    assert urljoin(destination.as_uri(), relocated.decode()) == urljoin(
        source.as_uri(), reference.decode()
    )


@pytest.mark.parametrize(
    "reference",
    (
        b"https://example.test/cover.png",
        b"file:///covers/front.png",
        b"/covers/front.png",
        b"//example.test/covers/front.png",
    ),
)
def test_absolute_artwork_link_is_unchanged_when_moving(
    tmp_path: Path, reference: bytes
) -> None:
    source = tmp_path / "source.flac"
    destination = tmp_path / "Album" / "renamed.flac"

    assert relocate_picture_link(reference, source, destination) == reference
