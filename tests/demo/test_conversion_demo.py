"""Virtual-drive output feeds ordinary file conversion with no online requests."""

from pathlib import Path

import pytest
from splitting.test_split import read_audio

from openaudiocopy.application.conversion.job import run_conversion
from openaudiocopy.application.conversion.model import WAVE_OUTPUT, ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.application.extraction import extract
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.resources import FetchMode


def test_virtual_extraction_compression_decompression_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    album = album_by_key("quick")
    workspace = open_workspace(tmp_path / "workspace", album, Scenario.CLEAN)
    drive, token = workspace.drive, CancellationToken()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False),
    )
    extracted = extract(plan, drive, token, lambda _: None, None, FetchMode.OFFLINE)
    assert extracted.phase == JobPhase.COMPLETED, extracted.failure
    assert extracted.directory is not None
    original = next(extracted.directory.rglob("*.wav"))
    # The expectation comes from the independent virtual-disc source geometry.
    track = album.layout.tracks[0]
    expected = AlbumPcm(album.layout).read(
        SampleFramePosition(track.start * 588),
        SampleFrameCount((track.end - track.start) * 588),
    )
    assert read_audio(original) == expected
    queue = EncodingQueue(database=tmp_path / "workspace/conversion.sqlite3")
    try:
        paths = (original,)
        for options in (ConversionOptions(), ConversionOptions((WAVE_OUTPUT,))):
            converted = run_conversion(
                prepare_conversion(paths, tmp_path, options, token), queue, token
            )
            assert converted.status == "Completed", converted.error
            paths = tuple(t.request.destination for t in converted.tasks)
            assert read_audio(paths[0]) == expected
            assert read_audio(original) == expected
    finally:
        queue.close()
