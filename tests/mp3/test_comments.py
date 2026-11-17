"""Only OAC's numbered comment descriptions may be discarded without a warning."""

from pathlib import Path

import pytest
from encoding.helpers import pcm_input
from mutagen.id3 import COMM, ID3

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.encoding.id3 import read_metadata
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.encoding.mp3 import Mp3Adapter
from openaudiocopy.encoding.queue import EncodingQueue

from .test_integration import MP3


@pytest.mark.parametrize(
    ("description", "language", "warn"),
    [
        ("", "eng", False),
        ("Comment 0002", "eng", False),
        ("Comment 0256", "eng", False),
        ("Comment about mastering", "eng", True),
        ("Comment ", "eng", True),
        ("Comment 2", "eng", True),
        ("Comment 0001", "eng", True),
        ("Comment 0257", "eng", True),
        ("Comment 0002 extra", "eng", True),
        ("Comment 0002", "fra", True),
    ],
)
def test_comment_description_warning(
    tmp_path: Path, description: str, language: str, warn: bool
) -> None:
    path = tmp_path / "tagged.mp3"
    document = ID3()
    document.add(
        COMM(encoding=3, lang=language, desc=description, text=["The comment"])
    )
    document.save(path, v2_version=4)
    tags, warnings = read_metadata(path)
    assert tags.values == (("COMMENT", "The comment"),)
    assert bool(warnings) == warn


def test_conversion_previews_and_records_lost_comment_description(
    tmp_path: Path,
) -> None:
    source = pcm_input(tmp_path)
    path = tmp_path / "original.mp3"
    token = CancellationToken()
    adapter = Mp3Adapter()
    adapter.encode(
        source.path,
        path,
        source.digest,
        prepare_metadata(AudioTags(), MP3),
        MP3,
        adapter.resolve(MP3, token),
        token,
        lambda *_: None,
    )
    document = ID3()
    document.add(
        COMM(
            encoding=3,
            lang="eng",
            desc="Comment about mastering",
            text=["Original comment"],
        )
    )
    document.save(path, v2_version=4)
    before = path.read_bytes()
    plan = prepare_conversion((path,), tmp_path, ConversionOptions((MP3,)), token)
    assert any("description fields" in warning for warning in plan.warnings)
    queue = EncodingQueue()
    try:
        result = run_conversion(plan, queue, token)
        assert result.status == "Completed", result.error
        assert "description fields" in (plan.directory / "conversion.log").read_text()
        assert read_metadata(result.tasks[0].request.destination)[0].values == (
            ("COMMENT", "Original comment"),
        )
        assert path.read_bytes() == before
    finally:
        queue.close()
